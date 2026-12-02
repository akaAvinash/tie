from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")
MINUTE = timedelta(minutes=1)
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
NIFTY_SPOT = "NSE:NIFTY 50"


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    token: int
    lot_size: int
    expiry: date | None
    strike: float | None
    side: str | None


@dataclass(frozen=True, slots=True)
class Bar:
    time: datetime
    open: float
    high: float
    low: float
    close: float


def session_bounds(day: date) -> tuple[datetime, datetime]:
    return (
        datetime.combine(day, SESSION_OPEN, IST).astimezone(UTC),
        datetime.combine(day, SESSION_CLOSE, IST).astimezone(UTC),
    )
