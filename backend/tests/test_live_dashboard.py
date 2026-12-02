import json
import struct
from contextlib import nullcontext
from datetime import timedelta
from threading import Event

from fastapi.testclient import TestClient

from backend.app import app
from backend.live_dashboard import LiveDashboard
from backend.market import MINUTE, Bar, Instrument

from test_kite_stream import SPOT, ReplayClock, frame, spot_packet
from test_market_api import AUTH, SIGNALS, SNAPSHOT, auth_headers, contract, validate
from test_signal_engine import DAY, inputs, minutes


OPTION = Instrument("NFO:NIFTY26D0825100CE", 102, 65, DAY + timedelta(days=6), 25100, "CE")


def confirmed_minutes():
    for candle in minutes(inputs()):
        # The first minute carries the bucket's extremes and the last carries its close.
        yield Bar(candle.time, candle.open, candle.high, candle.low, candle.open)
        for offset in range(1, 4):
            yield Bar(candle.time + offset * MINUTE, candle.open, candle.open, candle.open, candle.open)
        yield Bar(
            candle.time + 4 * MINUTE, candle.open, max(candle.open, candle.close),
            min(candle.open, candle.close), candle.close,
        )


def liquid_option_packet(at):
    header = struct.pack(
        ">16I", OPTION.token, 18000, 1, 18000, 6500, 0, 0, 0, 0, 0, 0,
        int(at.timestamp()), 6500, 6500, 6500, int(at.timestamp()),
    )
    return header + struct.pack(">IIHxx", 650, 17950, 1) + bytes(48) + struct.pack(">IIHxx", 650, 18050, 1) + bytes(48)


class MarketSocket:
    def __init__(self, clock):
        self.clock = clock
        self.subscriptions = []
        self.sampled = Event()
        self.disconnect = Event()
        self.receives = 0

    def send(self, message):
        self.subscriptions.append(json.loads(message))

    def recv(self, *, timeout):
        self.receives += 1
        if self.receives == 1:
            return frame(spot_packet(self.clock(), price=25096))
        if self.receives == 2:
            self.clock.advance(1)
            return frame(spot_packet(self.clock(), price=25096), liquid_option_packet(self.clock()))
        if self.receives == 3:
            self.clock.advance(4)
            return frame(spot_packet(self.clock(), price=25096))
        self.sampled.set()
        if self.disconnect.wait(timeout):
            raise OSError("fixture disconnected")
        raise TimeoutError


class MarketData:
    def __init__(self, socket):
        self.socket = socket
        self.bars = list(confirmed_minutes())

    def instruments(self):
        return [SPOT, OPTION]

    def minute_candles(self, instrument, start, end):
        assert instrument == SPOT
        return [bar for bar in self.bars if start <= bar.time < end]

    def open_stream(self):
        return nullcontext(self.socket)


def test_live_kite_frames_rank_and_persist_through_the_authenticated_api(monkeypatch, contract):
    clock = ReplayClock(45 * 60)
    stream = MarketSocket(clock)
    source = MarketData(stream)
    monkeypatch.setenv("TIE_LIVE", "1")
    monkeypatch.setenv("TIE_LOCAL_PASSWORD", AUTH[1])
    monkeypatch.setenv("KITE_API_KEY", "fixture-key")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr("backend.app.KiteMarketData", lambda key, token: source)
    monkeypatch.setattr("backend.app.LiveDashboard", lambda broker, path: LiveDashboard(broker, path, clock=clock))

    with TestClient(app) as http:
        try:
            assert stream.sampled.wait(5), "the live worker did not consume fixture quotes"
            assert http.get(SNAPSHOT).status_code == 401
            assert {"a": "subscribe", "v": [SPOT.token]} in stream.subscriptions
            assert {"a": "mode", "v": ["full", [OPTION.token]]} in stream.subscriptions
            headers = auth_headers(AUTH)
            response = http.get(SNAPSHOT, headers=headers)
            assert response.headers["cache-control"] == "no-store"
            payload = response.json()
            validate(contract, SNAPSHOT, "get", "200", payload)
            assert (payload["mode"], payload["stale"], payload["option_quote_status"]) == ("live", False, "available")
            assert payload["direction"] == "BUY_CE"
            assert payload["candles"] and payload["candles_5m"]
            candidate, = payload["candidates"]
            assert candidate["symbol"] == OPTION.symbol.removeprefix("NFO:")
            assert (candidate["bid"], candidate["ask"]) == (179.5, 180.5)
            signal, = http.get(SIGNALS, headers=headers).json()
            assert signal["id"] == payload["signal"]["id"]
            assert signal["outcome"] == "pending"

            clock.advance(2)
            expired = http.get(SNAPSHOT, headers=headers).json()
            assert (expired["stale"], expired["direction"], expired["option_quote_status"]) == (False, "WAIT", "stale")
            assert expired["candidates"] == [] and expired["signal"] is None
            assert http.get(SIGNALS, headers=headers).json() == [signal]
            clock.advance(4)
            stale = http.get(SNAPSHOT, headers=headers).json()
            assert stale["stale"] and stale["candles"] == payload["candles"]
        finally:
            stream.disconnect.set()


def test_live_liveness_remains_available_when_broker_credentials_are_missing(monkeypatch):
    monkeypatch.setenv("TIE_LIVE", "1")
    monkeypatch.setenv("TIE_LOCAL_PASSWORD", AUTH[1])
    monkeypatch.delenv("KITE_ACCESS_TOKEN", raising=False)
    with TestClient(app) as http:
        assert http.get("/health").status_code == 200
        assert http.get(SNAPSHOT).status_code == 401
        response = http.get(SNAPSHOT, headers=auth_headers(AUTH))
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
