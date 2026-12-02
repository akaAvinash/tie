"""Normalized quotes and session-aligned NIFTY candles for live consumers."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from threading import Lock

from .market import IST, MINUTE, NIFTY_SPOT, Bar, Instrument, session_bounds
from .models import Candle

_MAX_TOKENS = 3000
_OPTION_SYMBOL = re.compile(r"NFO:NIFTY[0-9][A-Z0-9]+(?:CE|PE)")


@dataclass(frozen=True, slots=True)
class DepthLevel:
    price: float
    quantity: int
    orders: int


@dataclass(frozen=True, slots=True)
class MarketQuote:
    instrument: Instrument
    quote_time: datetime
    last_price: float | None
    volume: int | None = None
    oi: int | None = None
    bids: tuple[DepthLevel, ...] = ()
    asks: tuple[DepthLevel, ...] = ()
    available_at: datetime | None = None

    @property
    def bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    @property
    def ask(self) -> float | None:
        return self.asks[0].price if self.asks else None


@dataclass(frozen=True, slots=True)
class LiveSnapshot:
    as_of: datetime
    stale: bool
    spot: MarketQuote | None
    quotes: tuple[MarketQuote, ...]
    missing_minutes: tuple[datetime, ...]
    one_minute: tuple[Candle, ...]
    five_minute: tuple[Candle, ...]
    fifteen_minute: tuple[Candle, ...]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _weekday(day: date) -> bool:
    return day.weekday() < 5


def _as_utc(at: datetime) -> datetime:
    if at.utcoffset() is None:
        raise ValueError("Market timestamps must include a time zone.")
    return at.astimezone(UTC)


def _minute(at: datetime) -> datetime:
    return at.replace(second=0, microsecond=0)


def _candle(rows: list[Bar], *, closed: bool) -> Candle:
    return Candle(
        time=rows[0].time, open=rows[0].open, high=max(row.high for row in rows),
        low=min(row.low for row in rows), close=rows[-1].close, closed=closed,
    )


def _candles(bars: list[Bar], now: datetime, width: int) -> tuple[Candle, ...]:
    period = width * MINUTE
    buckets: dict[datetime, list[Bar]] = {}
    for bar in bars:
        opening, _ = session_bounds(bar.time.astimezone(IST).date())
        start = opening + ((bar.time - opening) // period) * period
        buckets.setdefault(start, []).append(bar)

    candles = []
    for start, rows in buckets.items():
        if any(row.time != start + index * MINUTE for index, row in enumerate(rows)):
            continue
        end = start + period
        if start <= now < end:
            candles.append(_candle(rows, closed=False))
        elif end <= now and len(rows) == width:
            candles.append(_candle(rows, closed=True))
    return tuple(candles)


class LiveMarket:
    """Keep one worker's live state and expose consistent snapshots to readers.

    The default calendar is weekday regular hours. Pass the exchange holiday
    predicate as is_session when integrating an exchange calendar.
    """

    def __init__(
        self,
        spot: Instrument,
        candidates: Iterable[Instrument] = (),
        *,
        clock: Callable[[], datetime] = _utc_now,
        is_session: Callable[[date], bool] = _weekday,
        spot_max_age: timedelta = timedelta(seconds=5),
        option_max_age: timedelta = timedelta(seconds=5),
        history_days: int = 7,
    ):
        if spot.symbol != NIFTY_SPOT or spot.side is not None or spot.token < 1:
            raise ValueError("The live spot instrument must be the discovered NIFTY 50 index.")
        if not timedelta(0) < spot_max_age < MINUTE or option_max_age <= timedelta(0):
            raise ValueError("Quote freshness limits must be positive and spot freshness below one minute.")
        if history_days < 0:
            raise ValueError("History days must be nonnegative.")

        self.spot_instrument = spot
        self._clock = clock
        self._is_session = is_session
        self._spot_max_age = spot_max_age
        self._option_max_age = option_max_age
        self._history_days = timedelta(days=history_days)
        self._lock = Lock()
        self._connected_at: datetime | None = None
        self._observed_day: date | None = None
        self._quotes: dict[int, MarketQuote] = {}
        self._minutes: dict[datetime, Bar] = {}
        self._forming: Bar | None = None
        self._forming_complete = False
        self._subscriptions = {spot.token: spot}
        self._known_instruments = self._subscriptions.copy()
        self.set_candidates(candidates)

    def set_candidates(self, candidates: Iterable[Instrument]) -> None:
        """Replace the requested option set using current instruments from discovery."""
        subscriptions = {self.spot_instrument.token: self.spot_instrument}
        symbols = {self.spot_instrument.symbol}
        for option in candidates:
            if (
                not _OPTION_SYMBOL.fullmatch(option.symbol)
                or option.side not in ("CE", "PE")
                or not option.symbol.endswith(option.side)
                or option.expiry is None
                or option.strike is None
                or option.lot_size < 1
                or option.token < 1
                or option.token in subscriptions
                or option.symbol in symbols
            ):
                raise ValueError("Candidate subscriptions must be unique discovered NIFTY options.")
            subscriptions[option.token] = option
            symbols.add(option.symbol)
            if len(subscriptions) > _MAX_TOKENS:
                raise ValueError("Kite allows at most 3000 instruments per connection.")

        with self._lock:
            if any(
                token in self._known_instruments and instrument != self._known_instruments[token]
                for token, instrument in subscriptions.items()
            ):
                raise ValueError("A Kite token was reused. Create a feed with the new instrument master.")
            self._known_instruments.update(subscriptions)
            self._quotes = {token: quote for token, quote in self._quotes.items() if token in subscriptions}
            self._subscriptions = subscriptions

    def subscriptions(self) -> dict[int, Instrument]:
        with self._lock:
            today = _as_utc(self._clock()).astimezone(IST).date()
            return {
                token: instrument for token, instrument in self._subscriptions.items()
                if instrument.expiry is None or instrument.expiry >= today
            }

    def set_connected(self, connected: bool) -> None:
        with self._lock:
            self._connected_at = _as_utc(self._clock()) if connected else None
            self._quotes.clear()
            self._forming = None
            self._forming_complete = False

    def accept(self, quotes: Iterable[MarketQuote]) -> bool:
        """Apply a frame in wire order. Return whether it delivered a fresh spot quote."""
        with self._lock:
            now = _as_utc(self._clock())
            day = now.astimezone(IST).date()
            opening, closing = session_bounds(day)
            if self._connected_at is None or not self._is_session(day):
                return False

            fresh_spot = False
            for quote in quotes:
                token = quote.instrument.token
                if self._subscriptions.get(token) != quote.instrument:
                    continue
                at = _as_utc(quote.quote_time)
                if (
                    at > now or at < self._connected_at.replace(microsecond=0)
                    or not opening <= at < closing
                    or (quote.instrument.expiry is not None and quote.instrument.expiry < day)
                ):
                    continue
                previous = self._quotes.get(token)
                if previous is not None and previous.quote_time > at:
                    continue
                if token == self.spot_instrument.token:
                    if quote.last_price is None:
                        continue
                    if self._observed_day != day:
                        self._observed_day = day
                        self._prune(day - self._history_days)
                    self._accept_spot(at, quote.last_price, previous)
                    fresh_spot |= now - at <= self._spot_max_age
                self._quotes[token] = replace(quote, quote_time=at, available_at=now)
            return fresh_spot

    def _accept_spot(self, at: datetime, price: float, previous: MarketQuote | None) -> None:
        start = _minute(at)
        opening, _ = session_bounds(at.astimezone(IST).date())
        previous_in_session = previous is not None and previous.quote_time >= opening
        continuous = previous_in_session and at - previous.quote_time <= self._spot_max_age
        row = self._forming
        if row is not None and row.time == start:
            self._forming = Bar(start, row.open, max(row.high, price), min(row.low, price), price)
            self._forming_complete &= continuous
            return
        if row is not None and self._forming_complete and continuous and row.time + MINUTE == start:
            self._minutes.setdefault(row.time, row)
        self._forming = Bar(start, price, price, price, price)
        self._forming_complete = (
            self._connected_at <= start and at - start <= self._spot_max_age
            and (continuous or at == start or not previous_in_session)
        )

    def seed_history(self, bars: Iterable[Bar]) -> None:
        """Add already validated spot minutes from local warmup or Kite history."""
        with self._lock:
            now = _as_utc(self._clock())
            today = now.astimezone(IST).date()
            earliest = today - self._history_days
            self._prune(earliest)
            for bar in bars:
                start = _as_utc(bar.time)
                day = start.astimezone(IST).date()
                opening, closing = session_bounds(day)
                if (
                    start == _minute(start) and earliest <= day
                    and opening <= start < closing and start + MINUTE <= now and self._is_session(day)
                ):
                    self._minutes.setdefault(start, replace(bar, time=start))
                    if day == today:
                        self._observed_day = day

    def gap_window(self, grace: timedelta) -> tuple[datetime, datetime] | None:
        """Return one REST range covering missing or suspect closed minutes today."""
        with self._lock:
            now = _as_utc(self._clock())
            day = now.astimezone(IST).date()
            # Without evidence of a session, poll the stream without requesting history.
            if self._observed_day != day:
                return None
            opening, closing = session_bounds(day)
            # Grace only delays the historical request, never the stale flag.
            missing = self._missing_minutes(now, min(closing, _minute(now - grace)), opening)
            return (missing[0], missing[-1] + MINUTE) if missing else None

    def _missing_minutes(
        self, now: datetime, end: datetime, opening: datetime,
    ) -> tuple[datetime, ...]:
        if not self._is_session(now.astimezone(IST).date()):
            return ()
        expected = (opening + offset * MINUTE for offset in range((end - opening) // MINUTE))
        return tuple(start for start in expected if start not in self._minutes)

    def _prune(self, earliest: date) -> None:
        cutoff, _ = session_bounds(earliest)
        self._minutes = {start: bar for start, bar in self._minutes.items() if start >= cutoff}

    def snapshot(self) -> LiveSnapshot:
        with self._lock:
            now = _as_utc(self._clock())
            day = now.astimezone(IST).date()
            opening, closing = session_bounds(day)
            self._prune(day - self._history_days)
            missing = self._missing_minutes(now, min(closing, _minute(now)), opening)
            in_session = opening <= now < closing and self._is_session(day)
            fresh = [
                quote for token, quote in self._quotes.items()
                if in_session and opening <= quote.quote_time <= now
                and now - quote.quote_time <= (
                    self._spot_max_age if token == self.spot_instrument.token else self._option_max_age
                )
            ]
            spot = next((quote for quote in fresh if quote.instrument == self.spot_instrument), None)
            options = tuple(sorted(
                (quote for quote in fresh if quote.instrument != self.spot_instrument),
                key=lambda quote: quote.instrument.symbol,
            ))
            bars = [bar for start, bar in sorted(self._minutes.items()) if start + MINUTE <= now]
            if spot is not None and self._forming is not None and self._forming.time == _minute(now):
                bars.append(self._forming)

        return LiveSnapshot(
            now, spot is None or bool(missing), spot, options, missing,
            _candles(bars, now, 1), _candles(bars, now, 5),
            _candles(bars, now, 15),
        )
