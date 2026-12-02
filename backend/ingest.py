"""Cache read-only NIFTY 50 market data for a regular IST session and its warmup."""

import argparse
import os
from datetime import UTC, date, datetime, timedelta

from .kite import KiteError, KiteMarketData
from .market import IST, MINUTE, NIFTY_SPOT, session_bounds
from .replay import WARMUP_DAYS, database_path
from .store import Store


def ingest(
    broker: KiteMarketData, store: Store, day: date, now: datetime, warmup_days: int,
) -> dict[date, int]:
    today = now.astimezone(IST).date()
    if not 0 <= warmup_days <= WARMUP_DAYS:
        raise ValueError(f"Warmup days must be between 0 and {WARMUP_DAYS}.")
    if day > today:
        raise ValueError("The requested session is in the future.")
    instruments = store.instruments(today)
    if not instruments:
        instruments = broker.instruments()
        store.save_instruments(today, instruments)
    spot = next(instrument for instrument in instruments if instrument.symbol == NIFTY_SPOT)

    counts = {}
    for offset in range(warmup_days, -1, -1):
        session = day - timedelta(days=offset)
        opening, closing = session_bounds(session)
        end = min(closing, now.replace(second=0, microsecond=0))
        if end - opening < MINUTE:
            counts[session] = 0
            continue
        candles = broker.minute_candles(spot, opening, end)
        store.save_minutes(candles)
        counts[session] = len(candles)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--warmup-days", type=int, default=WARMUP_DAYS)
    args = parser.parse_args()
    api_key, access_token = os.getenv("KITE_API_KEY"), os.getenv("KITE_ACCESS_TOKEN")
    if not api_key or not access_token:
        parser.error("Set KITE_API_KEY and KITE_ACCESS_TOKEN for this process.")
    try:
        counts = ingest(
            KiteMarketData(api_key, access_token),
            Store(database_path()),
            args.day,
            datetime.now(UTC),
            args.warmup_days,
        )
    except (KiteError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    for day, count in counts.items():
        print(f"{day.isoformat()} · {count} completed spot minutes")


if __name__ == "__main__":
    main()
