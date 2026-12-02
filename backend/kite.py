"""Read-only Kite Connect v3 client for NIFTY 50 market data."""

import csv
import gzip
import io
import json
import logging
import re
import threading
import time
import zlib
from datetime import UTC, date, datetime
from http.client import HTTPException
from math import isfinite
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from websockets.exceptions import InvalidStatus, WebSocketException
from websockets.sync.client import ClientConnection, reconnect

from .market import IST, MINUTE, NIFTY_SPOT, Bar, Instrument

_BASE_URL = "https://api.kite.trade"
_STREAM_URL = "wss://ws.kite.trade"
# The handshake request line contains credentials. Disable protocol logging locally.
_STREAM_LOG = logging.Logger("tie.kite.socket")
_STREAM_LOG.disabled = True
_INSTRUMENT_FIELDS = {
    "instrument_token", "tradingsymbol", "expiry", "strike", "lot_size",
    "instrument_type", "segment", "exchange",
}


class KiteError(Exception):
    """A sanitized broker error suitable for a local operator to see."""


class KiteAuthenticationError(KiteError):
    """The broker refused the current session or data entitlement."""


class _KiteConnection(reconnect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


class _NoRedirect(HTTPRedirectHandler):
    # Authentication is only sent to the configured Kite Connect origin.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class KiteMarketData:
    def __init__(self, api_key: str, access_token: str):
        self._authorization = f"token {api_key}:{access_token}"
        self._stream_url = f"{_STREAM_URL}?{urlencode(dict(api_key=api_key, access_token=access_token))}"
        self._opener = build_opener(_NoRedirect())
        self._history_lock = threading.Lock()
        self._next_history_call = 0.0

    def open_stream(self) -> ClientConnection:
        """Open the read-only market socket without a proxy or redirects."""
        try:
            return _KiteConnection(
                self._stream_url, proxy=None, open_timeout=10, close_timeout=2, logger=_STREAM_LOG,
            ).connect()
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise KiteAuthenticationError("Kite denied the WebSocket session.") from None
            raise KiteError("Kite refused the WebSocket connection.") from None
        except (OSError, WebSocketException, ValueError):
            raise KiteError("Could not open the Kite WebSocket connection.") from None

    def _get(self, path: str, query: dict[str, str] | None = None) -> bytes:
        url = f"{_BASE_URL}{path}"
        if query:
            url += f"?{urlencode(query)}"
        request = Request(
            url,
            headers={"X-Kite-Version": "3", "Authorization": self._authorization},
            method="GET",
        )
        try:
            with self._opener.open(request, timeout=15) as response:
                return response.read()
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise KiteAuthenticationError("Kite denied access. Check the session token and data subscription.") from None
            if exc.code == 429:
                raise KiteError("Kite rate limit reached. Retry later.") from None
            raise KiteError(f"Kite market-data request failed (HTTP {exc.code}).") from None
        except (OSError, HTTPException, ValueError):
            raise KiteError("Could not read the Kite market-data response.") from None

    def instruments(self) -> list[Instrument]:
        content = self._get("/instruments")
        try:
            if content.startswith(b"\x1f\x8b"):
                content = gzip.decompress(content)
            return _parse_instruments(content.decode("utf-8-sig"))
        except (EOFError, TypeError, ValueError, csv.Error, OSError, zlib.error):
            raise KiteError("Kite returned an invalid instrument master.") from None

    def minute_candles(
        self, instrument: Instrument, start: datetime, end: datetime,
    ) -> list[Bar]:
        """Return one session's completed spot candles within [start, end)."""
        if instrument.symbol != NIFTY_SPOT or type(instrument.token) is not int or instrument.token < 1:
            raise ValueError("Historical candles are limited to the discovered NIFTY 50 index.")
        if start.utcoffset() is None or end.utcoffset() is None or not MINUTE <= end - start <= 375 * MINUTE:
            raise ValueError("Historical candle requests must span between one minute and one regular session.")
        query = {
            "from": start.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
            # Kite includes the bar whose opening timestamp equals 'to'.
            "to": (end - MINUTE).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._history_lock:
            wait = self._next_history_call - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_history_call = time.monotonic() + 1 / 3
            content = self._get(f"/instruments/historical/{instrument.token}/minute", query)
        try:
            return _parse_candles(content, start, end)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise KiteError("Kite returned invalid historical candle data.") from None


def _parse_instruments(text: str) -> list[Instrument]:
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    if not _INSTRUMENT_FIELDS.issubset(reader.fieldnames or []):
        raise ValueError("Missing Kite instrument master fields")
    instruments = {}
    tokens = set()
    for row in reader:
        symbol = row["tradingsymbol"]
        exchange = row["exchange"]
        segment = row["segment"]
        side = row["instrument_type"]
        expiry = strike = None
        if (exchange, segment, symbol) == ("NSE", "INDICES", "NIFTY 50"):
            side = None
        elif (
            (exchange, segment) == ("NFO", "NFO-OPT")
            and side in ("CE", "PE")
            and re.fullmatch(rf"NIFTY[0-9][A-Z0-9]+{side}", symbol)
        ):
            expiry = date.fromisoformat(row["expiry"])
            strike = float(row["strike"])
            if not isfinite(strike) or strike <= 0:
                raise ValueError("Invalid strike")
        else:
            continue
        qualified = f"{exchange}:{symbol}"
        token, lot_size = int(row["instrument_token"]), int(row["lot_size"])
        if token < 1 or lot_size < 0 or qualified in instruments or token in tokens:
            raise ValueError("Invalid or duplicate instrument")
        if side is not None and lot_size == 0:
            raise ValueError("Invalid or duplicate instrument")
        tokens.add(token)
        instruments[qualified] = Instrument(qualified, token, lot_size, expiry, strike, side)

    if NIFTY_SPOT not in instruments:
        raise ValueError("NIFTY 50 index missing from instrument master")
    return sorted(instruments.values(), key=lambda instrument: instrument.symbol)


def _parse_candles(content: bytes, start: datetime, end: datetime) -> list[Bar]:
    payload = json.loads(content)
    if payload["status"] != "success" or not isinstance(payload["data"]["candles"], list):
        raise ValueError("Kite historical response is not a candle list")
    bars = {}
    for stamp, opening, high, low, close, _volume in payload["data"]["candles"]:
        at = datetime.fromisoformat(stamp)
        if at.utcoffset() is None or at.second or at.microsecond:
            raise ValueError("Invalid candle time")
        at = at.astimezone(UTC)
        if at < start or at + MINUTE > end:
            continue
        if (
            any(type(value) not in (int, float) or not isfinite(value) for value in (opening, high, low, close))
            or not 0 < low <= min(opening, close) <= max(opening, close) <= high
            or at in bars
        ):
            raise ValueError("Invalid or duplicate OHLC data")
        bars[at] = Bar(at, opening, high, low, close)
    return [bars[at] for at in sorted(bars)]
