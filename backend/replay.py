"""Replay only complete, session-aligned candles from the cached NIFTY 50 minutes."""

import argparse
import os
import sys
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from .market import IST, MINUTE, Bar, session_bounds
from .models import Candle, Snapshot
from .store import Store
from .technicals import classify_structure, confirmed_swings

WARMUP_DAYS = 7
OPTIONS_UNAVAILABLE = "Historical option quotes and depth are unavailable in this replay."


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
        regime = "Uncertain"
        if not self.stale:
            swings = confirmed_swings(self.fifteen_minute, period=15 * MINUTE, as_of=self.as_of)
            regime = classify_structure(swings)
        return Snapshot(
            mode="replay", as_of=self.as_of, stale=self.stale, regime=regime, candles=self.fifteen_minute,
        )


class Replay:
    def __init__(self, store: Store, day: date, cutoff: datetime):
        self.opening, self.closing = session_bounds(day)
        if not self.opening <= cutoff <= self.closing:
            raise ValueError("Replay cutoff must be within the selected session.")
        start, _ = session_bounds(day - timedelta(days=WARMUP_DAYS))
        self.cutoff = cutoff
        minutes = store.minutes(start, cutoff)
        self._session_times = [bar.time for bar in minutes if bar.time >= self.opening]
        self._five_minute = _aggregate(minutes, 5)
        self._fifteen_minute = _aggregate(minutes, 15)

    def frame(self, as_of: datetime) -> ReplayFrame:
        if not self.opening <= as_of <= self.cutoff:
            raise ValueError("Replay frame is outside the loaded window.")
        expected = int((as_of - self.opening) // MINUTE)
        available = bisect_right(self._session_times, as_of - MINUTE)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--until", type=time.fromisoformat, help="IST replay cutoff (HH:MM)")
    args = parser.parse_args()
    try:
        cutoff = replay_cutoff(args.day, args.until)
    except ValueError as exc:
        parser.error(str(exc))
    replay = Replay(Store(database_path()), args.day, cutoff)
    print(OPTIONS_UNAVAILABLE, file=sys.stderr)
    for frame in replay.frames():
        print(frame.snapshot().model_dump_json())


if __name__ == "__main__":
    main()
