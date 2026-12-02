"""Subscribe to Kite market data and recover missing NIFTY spot minutes."""

import json
import logging
import struct
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from threading import Event, Lock

from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection

from .kite import KiteAuthenticationError, KiteError, KiteMarketData
from .live_market import DepthLevel, LiveMarket, MarketQuote
from .market import NIFTY_SPOT, Instrument

_LOG = logging.getLogger(__name__)
_U16 = struct.Struct(">H")
_U32 = struct.Struct(">I")
_DEPTH_LEVEL = struct.Struct(">IIHxx")


def _depth(packet: memoryview, offset: int) -> tuple[DepthLevel, ...]:
    return tuple(
        DepthLevel(price / 100, quantity, orders)
        for quantity, price, orders in _DEPTH_LEVEL.iter_unpack(packet[offset:offset + 60])
        if quantity and price
    )


def decode_ticks(
    message: bytes, subscriptions: Mapping[int, Instrument],
) -> tuple[MarketQuote, ...]:
    """Decode a complete Kite binary message. Ignore heartbeats and non-full packets."""
    if len(message) == 1:
        return ()
    if len(message) < 2:
        raise KiteError("Kite sent an invalid binary market-data frame.")

    frame = memoryview(message)
    count, = _U16.unpack_from(frame)
    offset = 2
    quotes = []
    for _ in range(count):
        if offset + 2 > len(frame):
            raise KiteError("Kite sent an invalid binary market-data frame.")
        length, = _U16.unpack_from(frame, offset)
        offset += 2
        if length < 8 or offset + length > len(frame):
            raise KiteError("Kite sent an invalid binary market-data frame.")
        packet = frame[offset:offset + length]
        offset += length
        token, last_price = struct.unpack_from(">II", packet)
        instrument = subscriptions.get(token)
        if instrument is None:
            continue

        price = last_price / 100 if last_price else None
        if instrument.symbol == NIFTY_SPOT and length == 32:
            timestamp, = _U32.unpack_from(packet, 28)
            if timestamp and price is not None:
                quotes.append(MarketQuote(instrument, datetime.fromtimestamp(timestamp, UTC), price))
        elif instrument.side in ("CE", "PE") and length == 184:
            timestamp, = _U32.unpack_from(packet, 60)
            if timestamp:
                volume, = _U32.unpack_from(packet, 16)
                oi, = _U32.unpack_from(packet, 48)
                quotes.append(MarketQuote(
                    instrument, datetime.fromtimestamp(timestamp, UTC), price, volume, oi,
                    _depth(packet, 64), _depth(packet, 124),
                ))

    if offset != len(frame):
        raise KiteError("Kite sent an invalid binary market-data frame.")
    return tuple(quotes)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_retries: int = 8
    initial_delay: float = 1
    max_delay: float = 30
    healthy_after: float = 30
    idle_timeout: float = 10

    def __post_init__(self):
        durations = (self.initial_delay, self.max_delay, self.healthy_after, self.idle_timeout)
        if (
            self.max_retries < 0 or not all(isfinite(value) and value > 0 for value in durations)
            or self.initial_delay > self.max_delay
        ):
            raise ValueError("Invalid Kite WebSocket retry policy.")


class KiteLiveFeed:
    """Run one stopping-event-controlled worker and expose its thread-safe market state."""

    def __init__(
        self,
        client: KiteMarketData,
        market: LiveMarket,
        *,
        retry: RetryPolicy = RetryPolicy(),
        recovery_interval: float = 5,
        recovery_grace: timedelta = timedelta(seconds=3),
        monotonic: Callable[[], float] = time.monotonic,
        on_update: Callable[[bool], None] | None = None,
    ):
        if not isfinite(recovery_interval) or recovery_interval <= 0 or recovery_grace < timedelta(0):
            raise ValueError("Invalid Kite historical gap recovery timing.")
        self.market = market
        self._client = client
        self._retry = retry
        self._recovery_interval = recovery_interval
        self._recovery_grace = recovery_grace
        self._next_recovery = float("-inf")
        self._monotonic = monotonic
        self._run_lock = Lock()
        self._on_update = on_update

    def _recover_if_due(self) -> None:
        if self._monotonic() < self._next_recovery:
            return
        try:
            gap = self.market.gap_window(self._recovery_grace)
            if gap is not None:
                self.market.seed_history(self._client.minute_candles(self.market.spot_instrument, *gap))
        except KiteAuthenticationError:
            raise
        except KiteError:
            _LOG.warning("Kite spot gap recovery failed. Missing minutes remain stale.")
        finally:
            self._next_recovery = self._monotonic() + self._recovery_interval

    @staticmethod
    def _update_subscriptions(
        socket: ClientConnection, previous: Mapping[int, Instrument], current: Mapping[int, Instrument],
    ) -> None:
        removed = sorted(previous.keys() - current.keys())
        if removed:
            socket.send(json.dumps({"a": "unsubscribe", "v": removed}))
        added = sorted(current.keys() - previous.keys())
        if added:
            socket.send(json.dumps({"a": "subscribe", "v": added}))
            socket.send(json.dumps({"a": "mode", "v": ["full", added]}))

    def _poll(self, socket: ClientConnection, stop: Event) -> Iterator[bool]:
        subscriptions = self.market.subscriptions()
        self._update_subscriptions(socket, {}, subscriptions)
        self.market.set_connected(True)
        last_frame = self._monotonic()
        while not stop.is_set():
            desired = self.market.subscriptions()
            if desired != subscriptions:
                self._update_subscriptions(socket, subscriptions, desired)
                subscriptions = desired
            received = False
            try:
                message = socket.recv(timeout=min(1, self._retry.idle_timeout))
            except TimeoutError:
                if self._monotonic() - last_frame >= self._retry.idle_timeout:
                    raise KiteError("The Kite WebSocket stopped sending frames.") from None
            else:
                received = True
                last_frame = self._monotonic()
                if isinstance(message, bytes):
                    self.market.accept(decode_ticks(message, subscriptions))
                else:
                    self._check_broker_message(message)
            if not stop.is_set():
                self._recover_if_due()
                if self._on_update is not None:
                    self._on_update(True)
            yield received

    @staticmethod
    def _check_broker_message(message: str) -> None:
        try:
            payload = json.loads(message)
        except ValueError:
            return
        if isinstance(payload, dict) and payload.get("type") == "error":
            raise KiteError("Kite reported a WebSocket subscription error.")

    def run(self, stop: Event) -> None:
        """Poll Kite until stopped or the consecutive reconnect budget is exhausted."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("This Kite feed is already running.")
        try:
            self._run(stop)
        finally:
            self._run_lock.release()

    def _run(self, stop: Event) -> None:
        retries = 0
        delay = self._retry.initial_delay
        while not stop.is_set():
            healthy = False
            try:
                with self._client.open_stream() as socket:
                    opened = self._monotonic()
                    try:
                        for received in self._poll(socket, stop):
                            if received and self._monotonic() - opened >= self._retry.healthy_after:
                                healthy = True
                    finally:
                        self.market.set_connected(False)
                        if self._on_update is not None:
                            self._on_update(False)
            except KiteAuthenticationError:
                raise
            except (KiteError, OSError, WebSocketException):
                if stop.is_set():
                    return
                if healthy:
                    retries = 0
                    delay = self._retry.initial_delay
                if retries >= self._retry.max_retries:
                    raise KiteError("The Kite WebSocket reconnect budget was exhausted.") from None
                retries += 1
                if stop.wait(delay):
                    return
                delay = min(delay * 2, self._retry.max_delay)
