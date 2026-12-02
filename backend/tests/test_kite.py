import gzip
import json
from datetime import UTC, date, datetime, timedelta
from http.client import IncompleteRead
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.kite import KiteError, KiteMarketData, _NoRedirect
from backend.market import NIFTY_SPOT, Instrument, session_bounds

MASTER = """instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange
101,1,NIFTY 50,NIFTY 50,0,,0,0,0,EQ,INDICES,NSE
102,2,NIFTY26DEC25000CE,,0,2026-12-29,25000,0.05,65,CE,NFO-OPT,NFO
103,3,NIFTY26D0824950PE,NIFTY,0,2026-12-08,24950,0.05,75,PE,NFO-OPT,NFO
104,4,NIFTYNXT5026DEC25000CE,,0,2026-12-29,25000,0.05,25,CE,NFO-OPT,NFO
105,5,NIFTY26DECFUT,,0,2026-12-29,0,0.05,65,FUT,NFO-FUT,NFO
106,6,NIFTY 50,NIFTY 50,0,,0,0,1,EQ,INDICES,BSE
"""
DAY = date(2026, 12, 2)
OPENING, _ = session_bounds(DAY)
SPOT = Instrument(NIFTY_SPOT, 101, 0, None, None, None)
ROW = ["2026-12-02T09:15:00+0530", 100, 104, 99, 101, 0]


@pytest.fixture
def kite(monkeypatch):
    client = KiteMarketData("fixture-key", "fixture-token")
    opener = Mock()
    monkeypatch.setattr(client, "_opener", opener)
    return client, opener.open


def historical_response(rows):
    return BytesIO(json.dumps({"status": "success", "data": {"candles": rows}}).encode())


@pytest.mark.parametrize("compress", [False, True])
def test_instrument_master_discovers_only_nifty_index_and_exact_options(kite, compress):
    client, request = kite
    content = MASTER.encode()
    request.return_value = BytesIO(gzip.compress(content) if compress else content)
    instruments = {instrument.symbol: instrument for instrument in client.instruments()}
    assert instruments == {
        NIFTY_SPOT: SPOT,
        "NFO:NIFTY26DEC25000CE": Instrument(
            "NFO:NIFTY26DEC25000CE", 102, 65, date(2026, 12, 29), 25000, "CE",
        ),
        "NFO:NIFTY26D0824950PE": Instrument(
            "NFO:NIFTY26D0824950PE", 103, 75, date(2026, 12, 8), 24950, "PE",
        ),
    }
    outbound = request.call_args.args[0]
    assert outbound.get_method() == "GET"
    assert outbound.full_url == "https://api.kite.trade/instruments"
    assert outbound.get_header("Authorization") == "token fixture-key:fixture-token"
    assert outbound.get_header("X-kite-version") == "3"


@pytest.mark.parametrize(
    "raw",
    [
        b"bad header",
        b"\x1f\x8b",
        b"\xff",
        MASTER.replace("NIFTY 50,NIFTY 50", "OTHER,OTHER").encode(),
        MASTER.replace("25000,0.05,65,CE", "inf,0.05,65,CE").encode(),
        MASTER.replace("25000,0.05,65,CE", "0,0.05,65,CE").encode(),
        MASTER.replace("102,2,", "101,2,").encode(),
        MASTER.replace("102,2,", "0,2,").encode(),
        MASTER.replace("0,0,0,EQ,INDICES,NSE", "0,0,-1,EQ,INDICES,NSE").encode(),
        MASTER.replace("0.05,65,CE", "0.05,0,CE").encode(),
        (MASTER + MASTER.splitlines()[2] + "\n").encode(),
    ],
)
def test_invalid_instrument_masters_fail_as_a_unit(kite, raw):
    client, request = kite
    request.return_value = BytesIO(raw)
    with pytest.raises(KiteError, match="invalid instrument master"):
        client.instruments()


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (401, "denied access"), (403, "denied access"), (429, "rate limit"),
        (302, "HTTP 302"), (500, "HTTP 500"),
        (OSError("private header"), "Could not read"),
        (IncompleteRead(b"private header"), "Could not read"),
    ],
)
def test_transport_errors_do_not_leak_response_or_credentials(kite, failure, message):
    client, request = kite
    request.side_effect = (
        HTTPError("https://api.kite.trade/instruments", failure, "private header", {}, BytesIO())
        if isinstance(failure, int) else failure
    )
    with pytest.raises(KiteError, match=message) as raised:
        client.instruments()
    assert "private header" not in str(raised.value)
    assert "fixture-token" not in str(raised.value)
    assert raised.value.__suppress_context__


def test_redirects_never_forward_authentication():
    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.invalid") is None


def test_history_uses_exchange_time_exclusive_end_and_three_calls_per_second(kite, monkeypatch):
    client, request = kite
    request.side_effect = [
        historical_response([
            ["2026-12-02T09:18:00+0530", *ROW[1:]],
            ["2026-12-02T09:16:00+0530", *ROW[1:]],
            ROW,
            ["2026-12-02T09:14:00+0530", *ROW[1:]],
        ]),
        historical_response([]),
    ]
    monotonic = Mock(side_effect=[100.0, 100.0, 100.1, 100.34])
    sleep = Mock()
    monkeypatch.setattr("backend.kite.time.monotonic", monotonic)
    monkeypatch.setattr("backend.kite.time.sleep", sleep)
    end = OPENING + timedelta(minutes=2)
    bars = client.minute_candles(SPOT, OPENING, end)
    assert [(bar.time, bar.open, bar.high, bar.low, bar.close) for bar in bars] == [
        (OPENING, 100, 104, 99, 101),
        (OPENING + timedelta(minutes=1), 100, 104, 99, 101),
    ]
    assert bars[0].time.tzinfo is UTC
    assert client.minute_candles(SPOT, OPENING, end) == []
    assert sleep.call_args.args[0] == pytest.approx(1 / 3 - 0.1)
    outbound = request.call_args.args[0]
    url = urlsplit(outbound.full_url)
    assert outbound.get_method() == "GET"
    assert url.path == "/instruments/historical/101/minute"
    assert parse_qs(url.query) == {"from": ["2026-12-02 09:15:00"], "to": ["2026-12-02 09:16:00"]}


@pytest.mark.parametrize(
    "rows",
    [
        {}, [ROW, ROW], [["2026-12-02T09:15:00", *ROW[1:]]],
        [["2026-12-02T09:15:05+0530", *ROW[1:]]],
        [[ROW[0], 100, 98, 99, 101, 0]],
        [[ROW[0], True, 104, 99, 101, 0]],
        [[ROW[0], 100, float("inf"), 99, 101, 0]],
    ],
)
def test_invalid_candles_fail_without_approximating(kite, rows):
    client, request = kite
    request.return_value = historical_response(rows)
    with pytest.raises(KiteError, match="invalid historical candle"):
        client.minute_candles(SPOT, OPENING, OPENING + timedelta(minutes=1))


@pytest.mark.parametrize("raw", [b"bad json", b"{}", b'{"status":"error"}'])
def test_malformed_broker_envelope(kite, raw):
    client, request = kite
    request.return_value = BytesIO(raw)
    with pytest.raises(KiteError, match="invalid historical candle"):
        client.minute_candles(SPOT, OPENING, OPENING + timedelta(minutes=1))


@pytest.mark.parametrize(
    ("instrument", "start", "end"),
    [
        (Instrument("NFO:NIFTY", 101, 1, None, None, None), OPENING, OPENING + timedelta(minutes=1)),
        (Instrument(NIFTY_SPOT, 0, 1, None, None, None), OPENING, OPENING + timedelta(minutes=1)),
        (SPOT, datetime(2026, 12, 2), OPENING + timedelta(minutes=1)),
        (SPOT, OPENING, datetime(2026, 12, 2)),
        (SPOT, OPENING, OPENING),
        (SPOT, OPENING, OPENING + timedelta(days=1)),
    ],
)
def test_invalid_history_requests_make_no_network_call(kite, instrument, start, end):
    client, request = kite
    with pytest.raises(ValueError):
        client.minute_candles(instrument, start, end)
    request.assert_not_called()
