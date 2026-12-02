"""Replay only complete, session-aligned candles from the cached NIFTY 50 minutes."""

import argparse
import os
import sys
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from .market import IST, MINUTE, Bar, session_bounds
from .models import Candle, Snapshot
from .store import Store
from .technicals import classify_structure, confirmed_swings

# The full evaluator ships in the parallel engine change. Keep the base checkout usable.
if find_spec(f"{__package__}.signal_engine") is not None:
    from .signal_engine import evaluate as evaluate_signal
else:
    evaluate_signal = None

WARMUP_DAYS = 7
OPTIONS_UNAVAILABLE = "Historical option quotes and depth are unavailable in this replay."
_DECEMBER_2 = date(2026, 12, 2)
_OPENING_WINDOW = 30 * MINUTE


def database_path() -> Path:
    return Path(os.environ.get("TIE_DB_PATH", "tie.db"))


def replay_cutoff(day: date, local_time: time | None) -> datetime:
    opening, closing = session_bounds(day)
    if local_time is None:
        return closing
    as_of = datetime.combine(day, local_time, IST).astimezone(UTC)
    if local_time.tzinfo is not None or not opening <= as_of <= closing:
        raise ValueError("Replay time must be within 09:15–15:30 IST.")
    return as_of


@dataclass(frozen=True, slots=True)
class ReplayFrame:
    as_of: datetime
    stale: bool
    five_minute: list[Candle]
    fifteen_minute: list[Candle]

    def snapshot(self) -> Snapshot:
        decision = None
        if evaluate_signal is not None:
            decision = evaluate_signal(
                self.fifteen_minute, self.five_minute, as_of=self.as_of, feed_stale=self.stale,
            )

        regime = "Uncertain"
        if decision is not None and decision.confirmed_at is not None:
            regime = decision.regime
        elif not self.stale:
            # Keep displaying confirmed structure outside the engine's alert window.
            swings = confirmed_swings(self.fifteen_minute, period=15 * MINUTE, as_of=self.as_of)
            regime = classify_structure(swings)
        return Snapshot(
            mode="replay", as_of=self.as_of, stale=self.stale, regime=regime,
            evidence_score=decision.evidence_score if decision is not None else None,
            candles=self.fifteen_minute, candles_5m=self.five_minute,
            option_quote_status="unavailable",
        )


class Replay:
    def __init__(self, store: Store, day: date, cutoff: datetime):
        self.opening, self.closing = session_bounds(day)
        if not self.opening <= cutoff <= self.closing:
            raise ValueError("Replay cutoff must be within the selected session.")
        start, _ = session_bounds(day - timedelta(days=WARMUP_DAYS))
        self.cutoff = cutoff
        minutes = [bar for bar in store.minutes(start, cutoff) if not (bar.time.second or bar.time.microsecond)]
        self._session_times = [bar.time for bar in minutes if bar.time >= self.opening]
        self._five_minute = _aggregate(minutes, 5)
        self._fifteen_minute = _aggregate(minutes, 15)

    def _completed_minutes(self, as_of: datetime) -> int:
        return bisect_right(self._session_times, as_of - MINUTE)

    def frame(self, as_of: datetime) -> ReplayFrame:
        if not self.opening <= as_of <= self.cutoff:
            raise ValueError("Replay frame is outside the loaded window.")
        expected = int((as_of - self.opening) // MINUTE)
        available = self._completed_minutes(as_of)
        five_end = bisect_right(self._five_minute, as_of - 5 * MINUTE, key=lambda candle: candle.time)
        fifteen_end = bisect_right(self._fifteen_minute, as_of - 15 * MINUTE, key=lambda candle: candle.time)
        return ReplayFrame(
            as_of,
            stale=expected == 0 or available != expected,
            five_minute=self._five_minute[:five_end],
            fifteen_minute=self._fifteen_minute[:fifteen_end],
        )

    def frames(self):
        as_of = self.opening + MINUTE
        while as_of <= self.cutoff:
            yield self.frame(as_of)
            as_of += MINUTE

    def coverage(self) -> list[str]:
        windows = (
            ("Opening window", self.opening + _OPENING_WINDOW),
            ("Full session", self.closing),
        )
        start = self.opening.astimezone(IST).strftime("%H:%M")
        lines = []
        for label, end in windows:
            checked_end = min(end, self.cutoff)
            expected = (end - self.opening) // MINUTE
            checked = (checked_end - self.opening) // MINUTE
            available = self._completed_minutes(checked_end)
            stop = end.astimezone(IST).strftime("%H:%M")
            lines.append(
                f"{label} {start} to {stop} IST: {available}/{expected} spot minutes "
                f"({checked - available} missing before cutoff, {expected - checked} beyond cutoff)."
            )
        return lines


def _aggregate(minutes: list[Bar], width: int) -> list[Candle]:
    buckets: dict[datetime, list[Bar]] = {}
    for bar in minutes:
        day = bar.time.astimezone(IST).date()
        opening, closing = session_bounds(day)
        if not opening <= bar.time < closing:
            continue
        offset = (bar.time - opening) // (width * MINUTE)
        start = opening + offset * width * MINUTE
        buckets.setdefault(start, []).append(bar)
    return [
        Candle(time=start, open=bars[0].open, high=max(bar.high for bar in bars),
               low=min(bar.low for bar in bars), close=bars[-1].close, closed=True)
        for start, bars in buckets.items()
        if len(bars) == width
    ]


def _december_2_fixture() -> list[Bar]:
    """Generate synthetic spot OHLC with warmup sessions and repeated rises and pullbacks."""
    bars = []
    for offset in range(-WARMUP_DAYS, 1):
        day = _DECEMBER_2 + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        opening, closing = session_bounds(day)
        for minute in range((closing - opening) // MINUTE):
            wave = (0, 15, 30, 15, 0, -15)[(minute // 15) % 6]
            price = 25_000 + offset * 20 + minute / 5 + wave
            bars.append(Bar(opening + minute * MINUTE, price, price + 3, price - 2, price + 1))
    return bars


def _print_replay(replay: Replay, source: str) -> None:
    engine = "deterministic signal engine" if evaluate_signal is not None else "market structure only"
    print(
        f"Replay source: {source}.", f"Replay evaluation: {engine}.",
        *replay.coverage(), OPTIONS_UNAVAILABLE, sep="\n", file=sys.stderr,
    )
    for frame in replay.frames():
        print(frame.snapshot().model_dump_json())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--until", type=time.fromisoformat, help="IST replay cutoff (HH:MM)")
    parser.add_argument(
        "--synthetic", action="store_true", help="Use isolated synthetic spot candles for 2026-12-02",
    )
    args = parser.parse_args()
    try:
        cutoff = replay_cutoff(args.day, args.until)
    except ValueError as exc:
        parser.error(str(exc))
    if args.synthetic:
        if args.day != _DECEMBER_2:
            parser.error("The synthetic fixture is available for 2026-12-02.")
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "synthetic.db")
            store.save_minutes(_december_2_fixture())
            _print_replay(Replay(store, args.day, cutoff), "synthetic December 2 NIFTY 50 spot fixture")
    else:
        _print_replay(Replay(Store(database_path()), args.day, cutoff), "local NIFTY 50 spot cache")


if __name__ == "__main__":
    main()
