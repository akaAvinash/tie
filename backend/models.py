from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat

Direction = Literal["BUY_CE", "BUY_PE", "WAIT"]
MarketRegime = Literal["Bullish", "Bearish", "Range-bound", "Uncertain"]
Verdict = Literal["correct", "incorrect", "inconclusive"]


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_as_utc)]


class Candle(BaseModel):
    time: UtcDatetime
    open: FiniteFloat
    high: FiniteFloat
    low: FiniteFloat
    close: FiniteFloat
    closed: bool


class Contract(BaseModel):
    symbol: str
    expiry: date
    strike: FiniteFloat
    side: Literal["CE", "PE"]
    quote_time: UtcDatetime
    bid: FiniteFloat | None = None
    ask: FiniteFloat | None = None
    delta: FiniteFloat | None = None
    score: FiniteFloat


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    note: str = Field(default="", max_length=1000)


class FeedbackReceipt(Feedback):
    revision: int = Field(ge=1)
    saved_at: UtcDatetime


class Signal(BaseModel):
    id: str
    created_at: UtcDatetime
    direction: Direction
    outcome: Literal["pending", "target_first", "stop_first", "expired", "ambiguous", "unavailable"]
    reasons: list[str]
    contract: Contract | None = None
    entry: FiniteFloat | None = None
    target: FiniteFloat | None = None
    stop: FiniteFloat | None = None
    spot_entry: FiniteFloat | None = None
    spot_target: FiniteFloat | None = None
    spot_invalidation: FiniteFloat | None = None
    evidence_score: FiniteFloat | None = None
    judge_status: Literal["off", "approve", "reject", "wait", "error"] | None = None
    feedback: Feedback | None = None


class Snapshot(BaseModel):
    mode: Literal["demo", "replay", "live"]
    as_of: UtcDatetime
    stale: bool
    direction: Direction = "WAIT"
    regime: MarketRegime = "Uncertain"
    evidence_score: FiniteFloat | None = None
    candles: list[Candle] = Field(default_factory=list)
    candles_5m: list[Candle] | None = None
    option_quote_status: Literal["available", "unavailable", "stale"] | None = None
    candidates: list[Contract] = Field(default_factory=list)
    signal: Signal | None = None
