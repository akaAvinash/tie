import json
import struct
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from threading import Event
from unittest.mock import Mock

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from backend.kite import KiteAuthenticationError, KiteError, KiteMarketData, _KiteConnection
from backend.kite_stream import KiteLiveFeed, RetryPolicy, decode_ticks
from backend.live_market import DepthLevel, LiveMarket
from backend.market import IST, MINUTE, NIFTY_SPOT, Bar, Instrument, session_bounds

DAY = date(2026, 12, 2)
OPENING, CLOSING = session_bounds(DAY)
SPOT = Instrument(NIFTY_SPOT, 101, 0, None, None, None)
CE = Instrument("NFO:NIFTY26DEC25000CE", 102, 65, date(2026, 12, 29), 25000, "CE")
PE = Instrument("NFO:NIFTY26DEC25000PE", 103, 65, date(2026, 12, 29), 25000, "PE")


def frame(*packets):
    return struct.pack(">H", len(packets)) + b"".join(
        struct.pack(">H", len(packet)) + packet for packet in packets
    )


def spot_packet(at, price=25123.45, token=SPOT.token):
    return struct.pack(">8I", token, round(price * 100), 0, 0, 0, 0, 0, int(at.timestamp()))


def option_packet(at, instrument=CE, best_bid=101.25):
    header = struct.pack(
        ">16I", instrument.token, 10230, 1, 10000, 1250, 10, 10, 0, 0, 0, 0,
        int((at - timedelta(minutes=2)).timestamp()), 245, 250, 225, int(at.timestamp()),
    )
    bids = struct.pack(">IIHxxIIHxx", 65, round(best_bid * 100), 1, 130, 10100, 2) + bytes(36)
    asks = struct.pack(">IIHxx", 195, 10350, 3) + bytes(48)
    return header + bids + asks


class ReplayClock:
    def __init__(self, seconds=0):
        self.seconds = seconds

    def __call__(self):
        return OPENING + timedelta(seconds=self.seconds)

    def advance(self, seconds):
        self.seconds += seconds

    def monotonic(self):
        return self.seconds


def ingest(market, *packets):
    return market.accept(decode_ticks(frame(*packets), market.subscriptions()))


def history_bar(at, price=25000):
    return Bar(at, price, price + 15, price - 5, price + 1)


def mock_stop(clock):
    event = Event()
    stop = Mock(spec=Event, wraps=event)
    stop.wait.side_effect = lambda delay: clock.advance(delay) or event.is_set()
    return event, stop


def sent(socket):
    return [json.loads(call.args[0]) for call in socket.send.call_args_list]


def subscriptions(*tokens):
    return [{"a": "subscribe", "v": list(tokens)}, {"a": "mode", "v": ["full", list(tokens)]}]


def test_mixed_packets_use_exchange_time_and_full_depth():
    at = OPENING + timedelta(seconds=9)
    quotes = decode_ticks(
        frame(spot_packet(at), option_packet(at, CE), option_packet(at, PE), spot_packet(at, token=999)),
        {101: SPOT, 102: CE, 103: PE},
    )
    spot, call, put = quotes
    assert all(quote.quote_time == at and quote.quote_time.tzinfo is UTC for quote in quotes)
    assert (spot.last_price, spot.volume, spot.oi, spot.bid, spot.ask) == (25123.45, None, None, None, None)
    assert (call.last_price, call.volume, call.oi, call.bid, call.ask) == (102.30, 1250, 245, 101.25, 103.5)
    assert call.bids == (DepthLevel(101.25, 65, 1), DepthLevel(101, 130, 2))
    assert call.asks == (DepthLevel(103.5, 195, 3),)
    assert put.instrument == PE
    assert decode_ticks(b"\x00", {101: SPOT}) == ()
    assert decode_ticks(frame(spot_packet(at)[:-4], option_packet(at)[:44]), {101: SPOT, 102: CE}) == ()


@pytest.mark.parametrize("invalid", [b"", b"\x00\x01", b"\x00\x01\x00\x00", b"\x00\x00tail"])
def test_invalid_frames_are_rejected_atomically(invalid):
    full = frame(spot_packet(OPENING))
    assert decode_ticks(full, {101: SPOT})
    with pytest.raises(KiteError, match="binary market-data frame"):
        decode_ticks(invalid, {101: SPOT})
    with pytest.raises(KiteError, match="binary market-data frame"):
        decode_ticks(full[:-1], {101: SPOT})


def test_candles_align_to_ist_and_close_only_after_the_next_minute_is_observed():
    clock = ReplayClock(-1)
    market = LiveMarket(SPOT, clock=clock)
    market.set_connected(True)
    clock.advance(1)
    for elapsed in range(0, 15 * 60, 5):
        clock.seconds = elapsed
        ingest(market, spot_packet(clock(), price=25000 + elapsed / 10))

    snapshot = market.snapshot()
    assert [(bar.time, bar.closed) for bar in snapshot.five_minute] == [
        (OPENING, True), (OPENING + 5 * MINUTE, True), (OPENING + 10 * MINUTE, False),
    ]
    assert not snapshot.fifteen_minute[0].closed
    assert snapshot.one_minute[-1].time == OPENING + 14 * MINUTE
    assert not snapshot.one_minute[-1].closed

    clock.seconds = 15 * 60
    pending = market.snapshot()
    assert pending.stale
    assert pending.missing_minutes == (OPENING + 14 * MINUTE,)
    assert not pending.fifteen_minute

    ingest(market, spot_packet(clock(), price=25010))
    snapshot = market.snapshot()
    assert not snapshot.stale
    assert not snapshot.missing_minutes
    closed, forming = snapshot.fifteen_minute
    assert closed.closed and not forming.closed
    assert closed.time == OPENING and closed.time.astimezone(IST).strftime("%H:%M") == "09:15"
    assert (closed.open, closed.high, closed.low, closed.close) == (25000, 25089.5, 25000, 25089.5)
    assert forming.time == OPENING + 15 * MINUTE and forming.open == 25010


def test_stale_and_out_of_order_quotes_never_masquerade_as_fresh_data():
    clock = ReplayClock()
    market = LiveMarket(SPOT, [CE, PE], clock=clock)
    market.set_connected(True)
    ingest(market, spot_packet(clock()), option_packet(clock(), CE), option_packet(clock(), PE))
    assert [quote.instrument for quote in market.snapshot().quotes] == [CE, PE]

    clock.advance(4)
    ingest(market, option_packet(clock(), CE, best_bid=105))
    ingest(market, option_packet(OPENING, CE, best_bid=100))
    ingest(market, option_packet(clock() + timedelta(seconds=1), CE, best_bid=120))
    clock.advance(2)
    snapshot = market.snapshot()
    assert snapshot.stale and snapshot.spot is None
    assert [(quote.instrument, quote.bid) for quote in snapshot.quotes] == [(CE, 105)]
    assert not snapshot.one_minute

    ingest(market, spot_packet(clock()))
    assert not market.snapshot().stale
    clock.seconds = 60
    ingest(market, spot_packet(clock()))
    assert market.snapshot().missing_minutes == (OPENING,)
    assert market.snapshot().stale
    assert not [bar for bar in market.snapshot().one_minute if bar.closed]


def test_history_preserves_confirmed_minutes_and_ignores_forming_and_non_session_rows():
    clock = ReplayClock(5 * 60 + 3)
    yesterday = DAY - timedelta(days=1)
    holiday = DAY - timedelta(days=2)
    market = LiveMarket(SPOT, clock=clock, is_session=lambda day: day != holiday)
    day_start, day_end = session_bounds(yesterday)
    holiday_open, _ = session_bounds(holiday)
    market.seed_history([history_bar(day_start + offset * MINUTE) for offset in range(5)])
    market.seed_history([
        history_bar(OPENING.astimezone(IST)), history_bar(OPENING, 50000),
        history_bar(OPENING + 5 * MINUTE), history_bar(OPENING - MINUTE),
        history_bar(day_end), history_bar(holiday_open),
        history_bar(OPENING + timedelta(seconds=75)),
    ])
    snapshot = market.snapshot()
    assert snapshot.five_minute[0].time == day_start
    assert snapshot.five_minute[0].closed
    assert snapshot.one_minute[-1].open == 25000
    assert snapshot.one_minute[-1].time.tzinfo is UTC
    assert market.gap_window(timedelta(seconds=3)) == (OPENING + MINUTE, OPENING + 5 * MINUTE)

    clock.seconds = -60 * 24 * 2 * 60 + 60
    market.set_connected(True)
    assert not ingest(market, spot_packet(clock()))
    assert market.snapshot().stale and not market.snapshot().missing_minutes
    assert market.gap_window(timedelta()) is None


def test_expired_and_rebound_option_tokens_are_excluded():
    clock = ReplayClock()
    expired = replace(CE, expiry=DAY - timedelta(days=1))
    market = LiveMarket(SPOT, [expired, PE], clock=clock)
    assert market.subscriptions() == {101: SPOT, 103: PE}
    with pytest.raises(ValueError, match="reused"):
        market.set_candidates([CE])
    with pytest.raises(ValueError, match="NIFTY options"):
        market.set_candidates([replace(PE, symbol="NFO:NIFTYNXT5026DEC25000PE")])
    with pytest.raises(ValueError, match="unique"):
        market.set_candidates([PE, PE])


def test_reconnect_recovers_a_partial_minute_and_retries_an_incomplete_rest_response():
    clock = ReplayClock(40)
    market = LiveMarket(SPOT, [CE], clock=clock)
    event, stop = mock_stop(clock)
    first = Mock()
    second = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.side_effect = [nullcontext(first), nullcontext(second)]
    broker.minute_candles.side_effect = [[history_bar(OPENING + MINUTE)], [history_bar(OPENING)]]
    feed = KiteLiveFeed(
        broker, market, retry=RetryPolicy(initial_delay=60, max_delay=60), monotonic=clock.monotonic,
    )

    def first_tick():
        return frame(spot_packet(clock()), option_packet(clock()))

    def network_loss():
        assert market.snapshot().spot is not None
        raise OSError("fixture connection dropped")

    def after_reconnecting():
        assert market.snapshot().spot is None and not market.snapshot().quotes
        clock.seconds = 125
        return frame(spot_packet(clock()), option_packet(clock()))

    def after_partial_recovery():
        assert market.snapshot().stale
        assert market.snapshot().missing_minutes == (OPENING,)
        clock.advance(5)
        return frame(spot_packet(clock()))

    def after_full_recovery():
        snapshot = market.snapshot()
        assert not snapshot.stale
        assert [bar.time for bar in snapshot.one_minute if bar.closed] == [OPENING, OPENING + MINUTE]
        assert market.gap_window(timedelta(seconds=3)) is None
        event.set()
        return b"\x00"

    first.recv.side_effect = lambda **kwargs: next(first_steps)()
    second.recv.side_effect = lambda **kwargs: next(second_steps)()
    first_steps = iter([first_tick, network_loss])
    second_steps = iter([after_reconnecting, after_partial_recovery, after_full_recovery])
    feed.run(stop)
    assert sent(first) == sent(second) == subscriptions(101, 102)
    assert [call.args for call in broker.minute_candles.call_args_list] == [
        (SPOT, OPENING, OPENING + 2 * MINUTE), (SPOT, OPENING, OPENING + MINUTE),
    ]
    assert market.snapshot().stale and not market.snapshot().quotes


def test_candidate_change_updates_subscriptions_and_clears_old_quotes():
    clock = ReplayClock()
    market = LiveMarket(SPOT, [CE], clock=clock)
    event, stop = mock_stop(clock)
    socket = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.return_value = nullcontext(socket)

    def change_candidates():
        market.set_candidates([PE])
        return frame(option_packet(clock(), CE))

    def next_option():
        return frame(option_packet(clock(), PE))

    def finish():
        assert [quote.instrument for quote in market.snapshot().quotes] == [PE]
        event.set()
        return b"\x00"

    steps = iter([change_candidates, next_option, finish])
    socket.recv.side_effect = lambda **kwargs: next(steps)()
    KiteLiveFeed(broker, market, monotonic=clock.monotonic).run(stop)
    assert sent(socket) == (
        subscriptions(101, 102) + [{"a": "unsubscribe", "v": [102]}] + subscriptions(103)
    )


def test_bounded_backoff_and_sanitized_failure():
    clock = ReplayClock()
    _, stop = mock_stop(clock)
    market = LiveMarket(SPOT, clock=clock)
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.side_effect = OSError("private fixture credential")
    policy = RetryPolicy(max_retries=4, initial_delay=1, max_delay=3)
    with pytest.raises(KiteError, match="reconnect budget") as error:
        KiteLiveFeed(broker, market, retry=policy, monotonic=clock.monotonic).run(stop)
    assert error.value.__suppress_context__
    assert broker.open_stream.call_count == 5
    assert [call.args[0] for call in stop.wait.call_args_list] == [1, 2, 3, 3]
    assert market.snapshot().stale


def test_authentication_failure_stops_without_reconnect():
    clock = ReplayClock()
    _, stop = mock_stop(clock)
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.side_effect = KiteAuthenticationError("Kite denied the WebSocket session.")
    with pytest.raises(KiteAuthenticationError):
        KiteLiveFeed(broker, LiveMarket(SPOT, clock=clock)).run(stop)
    stop.wait.assert_not_called()


def test_silent_socket_disconnects_without_promoting_forming_data():
    clock = ReplayClock()
    _, stop = mock_stop(clock)
    socket = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.return_value = nullcontext(socket)

    def no_frames(*, timeout):
        clock.advance(timeout)
        raise TimeoutError

    socket.recv.side_effect = no_frames
    market = LiveMarket(SPOT, clock=clock)
    policy = RetryPolicy(max_retries=0, idle_timeout=2)
    with pytest.raises(KiteError, match="reconnect budget"):
        KiteLiveFeed(broker, market, retry=policy, monotonic=clock.monotonic).run(stop)
    assert socket.recv.call_count == 2
    assert market.snapshot().stale and not market.snapshot().one_minute


@pytest.mark.parametrize(("status", "error_class"), [(302, KiteError), (403, KiteAuthenticationError)])
def test_transport_keeps_credentials_out_of_errors_and_socket_logs(monkeypatch, status, error_class):
    response = Response(
        status, "fixture reason", Headers({"Location": "wss://elsewhere.invalid/private"}), b"private",
    )
    client = KiteMarketData("fixture key", "fixture/token")
    failure = InvalidStatus(response)
    assert _KiteConnection.process_redirect(None, failure) is failure

    def fail(connection):
        assert connection.uri == "wss://ws.kite.trade?api_key=fixture+key&access_token=fixture%2Ftoken"
        assert connection.logger.disabled
        assert connection.proxy is None
        raise failure

    monkeypatch.setattr(_KiteConnection, "connect", fail)
    with pytest.raises(error_class) as error:
        client.open_stream()
    assert error.value.__suppress_context__
    assert "private" not in str(error.value) and "fixture" not in str(error.value)


def test_recovery_waits_for_session_data_and_caps_at_market_close():
    clock = ReplayClock((CLOSING - OPENING).total_seconds() - 1)
    market = LiveMarket(SPOT, clock=clock)
    market.set_connected(True)
    assert market.gap_window(timedelta(seconds=3)) is None
    assert ingest(market, spot_packet(clock()))
    clock.advance(4)
    assert not ingest(market, spot_packet(CLOSING))
    assert market.gap_window(timedelta(seconds=3)) == (OPENING, CLOSING)
    market.seed_history([history_bar(CLOSING - MINUTE), history_bar(CLOSING)])
    snapshot = market.snapshot()
    assert snapshot.stale and snapshot.spot is None
    assert [(row.time, row.closed) for row in snapshot.one_minute] == [(CLOSING - MINUTE, True)]
    assert not snapshot.five_minute


def test_zero_or_absent_exchange_fields_are_never_invented():
    absent_option_time = bytearray(option_packet(OPENING))
    struct.pack_into(">I", absent_option_time, 60, 0)
    assert not decode_ticks(
        frame(spot_packet(OPENING, price=0), spot_packet(OPENING)[:-4] + bytes(4), absent_option_time),
        {101: SPOT, 102: CE},
    )
    empty_book = bytearray(option_packet(OPENING))
    struct.pack_into(">I", empty_book, 4, 0)
    quote, = decode_ticks(frame(empty_book[:64] + bytes(120)), {102: CE})
    assert quote.last_price is quote.bid is quote.ask is None


def test_partial_stream_after_mid_minute_join_is_only_forming_until_repaired():
    clock = ReplayClock(30)
    market = LiveMarket(SPOT, clock=clock)
    market.set_connected(True)
    for second in range(30, 65, 5):
        clock.seconds = second
        ingest(market, spot_packet(clock()))
    snapshot = market.snapshot()
    assert snapshot.stale and snapshot.missing_minutes == (OPENING,)
    assert len(snapshot.one_minute) == 1 and not snapshot.one_minute[0].closed
    assert not snapshot.five_minute
    market.seed_history([history_bar(OPENING)])
    assert not market.snapshot().stale


def test_temporary_history_failure_keeps_stale_then_recovers_without_logging_body(caplog):
    clock = ReplayClock(65)
    market = LiveMarket(SPOT, clock=clock)
    event, stop = mock_stop(clock)
    socket = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.return_value = nullcontext(socket)
    broker.minute_candles.side_effect = [KiteError("private broker payload"), [history_bar(OPENING)]]

    def retry():
        assert market.snapshot().stale
        clock.advance(5)
        return frame(spot_packet(clock()))

    def finish():
        assert not market.snapshot().stale
        event.set()
        return b"\x00"

    steps = iter([lambda: frame(spot_packet(clock())), retry, finish])
    socket.recv.side_effect = lambda **kwargs: next(steps)()
    KiteLiveFeed(broker, market, monotonic=clock.monotonic).run(stop)
    assert sent(socket) == subscriptions(101)
    assert "Missing minutes remain stale" in caplog.text
    assert "private broker payload" not in caplog.text


def test_broker_text_error_stops_the_attempt_without_echoing_the_payload():
    clock = ReplayClock()
    _, stop = mock_stop(clock)
    market = LiveMarket(SPOT, clock=clock)
    socket = Mock()
    socket.recv.side_effect = [
        '{"type":"order","data":{"fixture":"private"}}',
        "non-JSON text",
        '{"type":"error","data":"private broker payload"}',
    ]
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.return_value = nullcontext(socket)
    with pytest.raises(KiteError, match="reconnect budget") as error:
        KiteLiveFeed(broker, market, retry=RetryPolicy(max_retries=0), monotonic=clock.monotonic).run(stop)
    assert "private" not in str(error.value)
    assert socket.recv.call_count == 3
    assert market.snapshot().stale


def test_stable_connection_resets_backoff_and_stopping_interrupts_retry():
    clock = ReplayClock()
    event, stop = mock_stop(clock)
    market = LiveMarket(SPOT, clock=clock)
    socket = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.side_effect = [OSError(), nullcontext(socket)]

    def heartbeat():
        clock.advance(2)
        assert market.snapshot().stale
        return bytes(1)

    def interrupt_backoff(delay):
        if stop.wait.call_count == 2:
            event.set()
        clock.advance(delay)
        return event.is_set()

    steps = iter([heartbeat, Mock(side_effect=OSError())])
    socket.recv.side_effect = lambda **kwargs: next(steps)()
    stop.wait.side_effect = interrupt_backoff
    policy = RetryPolicy(max_retries=1, healthy_after=2)
    KiteLiveFeed(broker, market, retry=policy, monotonic=clock.monotonic).run(stop)
    assert [call.args[0] for call in stop.wait.call_args_list] == [1, 1]
    assert market.snapshot().stale


def test_concurrent_worker_cannot_claim_running_feed_and_stop_wins_over_socket_error():
    clock = ReplayClock()
    stop = Event()
    market = LiveMarket(SPOT, clock=clock)
    socket = Mock()
    broker = Mock(spec=KiteMarketData)
    broker.open_stream.return_value = nullcontext(socket)
    feed = KiteLiveFeed(broker, market, monotonic=clock.monotonic)

    def finish(*, timeout):
        with pytest.raises(RuntimeError, match="already running"):
            feed.run(stop)
        stop.set()
        raise OSError

    socket.recv.side_effect = finish
    feed.run(stop)
    assert market.snapshot().stale
    broker.open_stream.assert_called_once()


def test_rest_authentication_failure_stops_the_worker():
    clock = ReplayClock(65)
    _, stop = mock_stop(clock)
    broker = Mock(spec=KiteMarketData)
    socket = Mock()
    broker.open_stream.return_value = nullcontext(socket)
    broker.minute_candles.side_effect = KiteAuthenticationError("Kite denied access.")
    socket.recv.return_value = frame(spot_packet(clock()))
    with pytest.raises(KiteAuthenticationError):
        KiteLiveFeed(broker, LiveMarket(SPOT, clock=clock), monotonic=clock.monotonic).run(stop)
    stop.wait.assert_not_called()


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"spot_max_age": MINUTE}, "freshness limits"),
        ({"history_days": -1}, "History days"),
        ({"clock": lambda: datetime(2026, 12, 2)}, "include a time zone"),
    ],
)
def test_invalid_market_configuration(settings, message):
    with pytest.raises(ValueError, match=message):
        LiveMarket(SPOT, **settings).snapshot()


def test_default_clock_and_invalid_spot_and_retry_configuration():
    assert LiveMarket(SPOT).snapshot().as_of.tzinfo is UTC
    with pytest.raises(ValueError, match="NIFTY 50 index"):
        LiveMarket(CE)
    with pytest.raises(ValueError, match="retry policy"):
        RetryPolicy(max_delay=0)
    with pytest.raises(ValueError, match="recovery timing"):
        KiteLiveFeed(Mock(spec=KiteMarketData), LiveMarket(SPOT), recovery_interval=0)


def test_operating_system_websocket_failure_is_sanitized(monkeypatch):
    def fail(connection):
        raise OSError("private fixture credential")

    monkeypatch.setattr(_KiteConnection, "connect", fail)
    with pytest.raises(KiteError, match="Could not open the Kite WebSocket") as error:
        KiteMarketData("fixture key", "fixture/token").open_stream()
    assert error.value.__suppress_context__ and "private" not in str(error.value)
