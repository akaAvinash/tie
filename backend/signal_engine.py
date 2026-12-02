"""Pure technical evaluation and alert eligibility for NIFTY 50 live and replay."""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import linear_regression
from typing import Literal

from .market import IST, MINUTE, session_bounds
from .models import Candle, MarketRegime
from .signal_indicators import atr, candle_points, ema, heikin_ashi_bodies, rsi
from .technicals import Swing, classify_structure, confirmed_swings

ENGINE_VERSION = "1"
FIVE_MINUTES = 5 * MINUTE
FIFTEEN_MINUTES = 15 * MINUTE
_WARMUP_BARS = 50
_LEVEL_CLUSTER_ATR = 0.25

Bias = Literal["BULLISH", "BEARISH", "WAIT"]
OptionSide = Literal["CE", "PE"]


@dataclass(frozen=True, slots=True)
class SignalConfig:
    """Initial strategy settings for replay and live evaluation."""

    threshold: int = 75
    minimum_margin: int = 15
    breakout_atr: float = 0.10
    invalidation_atr: float = 0.25
    minimum_reward_risk: float = 1.5
    min_atr_fraction: float = 0.00025
    max_atr_fraction: float = 0.02
    require_retest: bool = False
    cooldown: timedelta = timedelta(minutes=15)
    quote_max_age: timedelta = timedelta(seconds=5)

    def __post_init__(self) -> None:
        if not (0 <= self.threshold <= 100 and 0 <= self.minimum_margin <= 100):
            raise ValueError("Scores and margins must be between 0 and 100.")
        for value in (self.breakout_atr, self.invalidation_atr, self.minimum_reward_risk):
            if not isfinite(value) or value <= 0:
                raise ValueError("ATR buffers and minimum reward/risk must be finite and positive.")
        if not 0 < self.min_atr_fraction <= self.max_atr_fraction <= 1:
            raise ValueError("ATR fractions must form a positive interval within (0, 1].")
        if self.cooldown < timedelta(0) or self.quote_max_age < timedelta(0):
            raise ValueError("Cooldown and maximum quote age must be nonnegative.")


DEFAULT_CONFIG = SignalConfig()


@dataclass(frozen=True, slots=True)
class Evidence:
    structure: int
    trendline: int
    candles: int
    timeframe: int
    rsi: int
    heikin_ashi: int
    volatility: int

    @property
    def score(self) -> int:
        return (
            self.structure + self.trendline + self.candles + self.timeframe
            + self.rsi + self.heikin_ashi + self.volatility
        )


@dataclass(frozen=True, slots=True)
class SpotLevels:
    entry: float
    invalidation: float
    target: float
    reward_risk: float


@dataclass(frozen=True, slots=True)
class TechnicalDecision:
    as_of: datetime
    confirmed_at: datetime | None = None
    bias: Bias = "WAIT"
    regime: MarketRegime = "Uncertain"
    reasons: tuple[str, ...] = ()
    bullish: Evidence | None = None
    bearish: Evidence | None = None
    levels: SpotLevels | None = None
    setup_id: str | None = None
    engine_version: str = ENGINE_VERSION

    @property
    def evidence_score(self) -> int | None:
        if self.bullish is None or self.bearish is None:
            return None
        return max(self.bullish.score, self.bearish.score)

    @property
    def option_side(self) -> OptionSide | None:
        if self.bias == "BULLISH":
            return "CE"
        if self.bias == "BEARISH":
            return "PE"
        return None


@dataclass(frozen=True, slots=True)
class AlertState:
    emitted_setup_ids: frozenset[str] = frozenset()
    last_alert_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AlertGate:
    reason: str
    next_state: AlertState | None = None

    @property
    def allowed(self) -> bool:
        return self.next_state is not None


def _visible(candles: Sequence[Candle], period: timedelta, as_of: datetime) -> list[Candle]:
    return [candle for candle in candles if candle.closed and candle.time + period <= as_of]


def _valid_series(candles: Sequence[Candle], period: timedelta) -> bool:
    previous_time = None
    for candle in candles:
        opening, closing = session_bounds(candle.time.astimezone(IST).date())
        if not opening <= candle.time <= closing - period or (candle.time - opening) % period:
            return False
        if previous_time is not None:
            if candle.time <= previous_time or opening <= previous_time < candle.time - period:
                return False
        if not 0 < candle.low <= min(candle.open, candle.close) <= max(candle.open, candle.close) <= candle.high:
            return False
        previous_time = candle.time
    return True


def _session_complete(
    candles: Sequence[Candle], period: timedelta, opening: datetime, as_of: datetime,
) -> bool:
    expected = (as_of - opening) // period
    return sum(candle.time >= opening for candle in candles) == expected


def _project_line(pivots: Sequence[Swing], indices: dict[datetime, int], index: int) -> float | None:
    if len(pivots) < 2:
        return None
    recent = pivots[-3:]
    _, intercept = linear_regression(
        [indices[pivot.time] - index for pivot in recent], [pivot.price for pivot in recent],
    )
    return intercept


def _five_minute_confirms(candles: Sequence[Candle], side: int) -> bool:
    previous, current = candles[-2:]
    return side * (current.close - previous.close) > 0 and side * (current.close - current.open) > 0


def _evidence(
    side: int, *, structure: bool, trendline: bool, candles: int,
    five_minute: bool, ema_spread: float, momentum: float, ha: tuple[float, float], volatility: bool,
) -> Evidence:
    return Evidence(
        25 * structure, 20 * trendline, candles, 10 * five_minute + 5 * (side * ema_spread > 0),
        10 * (5 <= side * (momentum - 50) <= 25), 10 * all(side * body > 0 for body in ha),
        5 * volatility,
    )


def _retested(
    candles: Sequence[Candle], *, side: int, pivots: Sequence[Swing], indices: dict[datetime, int],
    opening_level: float, trigger: float, buffer: float, config: SignalConfig,
) -> bool:
    previous, current = candles[-2:]
    earlier_pivots = [pivot for pivot in pivots if pivot.available_at <= current.time]
    earlier_line = _project_line(earlier_pivots, indices, len(candles) - 2)
    if earlier_line is None:
        return False
    previous_trigger = side * max(side * earlier_line, side * opening_level)
    previous_buffer = config.breakout_atr * atr(candles[:-1])
    if side * (previous.close - previous_trigger) <= previous_buffer:
        return False
    extreme = current.low if side == 1 else current.high
    return abs(extreme - trigger) <= buffer


def _spot_levels(
    entry: float, side: int, *, protect: Sequence[Swing], opposing: Sequence[Swing],
    invalidation_buffer: float, cluster_width: float,
) -> tuple[Swing, SpotLevels] | None:
    anchor = next((pivot for pivot in reversed(protect) if side * (entry - pivot.price) > 0), None)
    opposing_prices = sorted(side * pivot.price for pivot in opposing)
    target_index = bisect_right(opposing_prices, side * entry)
    if anchor is None or target_index == len(opposing_prices):
        return None
    target = opposing_prices[target_index]
    # Adjacent pivots within the ATR buffer belong to the same level. An entry inside
    # that cluster needs more clearance before it can use a farther cluster as target.
    if target_index > 0 and target - opposing_prices[target_index - 1] <= cluster_width:
        return None
    invalidation = anchor.price - side * invalidation_buffer
    if invalidation <= 0:
        return None
    reward_risk = (target - side * entry) / (side * (entry - invalidation))
    return anchor, SpotLevels(entry, invalidation, side * target, reward_risk)


def evaluate(
    fifteen_minute: Sequence[Candle], five_minute: Sequence[Candle], *, as_of: datetime,
    feed_stale: bool, config: SignalConfig = DEFAULT_CONFIG,
) -> TechnicalDecision:
    """Evaluate ordered session-aligned candles, with start timestamps and an aware cutoff.

    The adapter supplies its underlying feed-health flag, current-session candles from
    09:15 IST, and at least 50 visible 15m candles across the current and prior sessions.
    Evidence always uses the 5m closes through the primary 15m close. Later 5m bars are
    checked for feed completeness and become evidence at the next primary close.
    """
    if as_of.utcoffset() is None:
        raise ValueError("as_of must include a timezone.")
    as_of = as_of.astimezone(UTC)
    day = as_of.astimezone(IST).date()
    opening, closing = session_bounds(day)
    decision = TechnicalDecision(as_of)
    if not opening + 30 * MINUTE <= as_of <= closing - FIFTEEN_MINUTES:
        return replace(decision, reasons=("outside_signal_window",))
    if feed_stale:
        return replace(decision, reasons=("stale_feed",))

    primary = _visible(fifteen_minute, FIFTEEN_MINUTES, as_of)
    confirmation = _visible(five_minute, FIVE_MINUTES, as_of)
    if not _valid_series(primary, FIFTEEN_MINUTES) or not _valid_series(confirmation, FIVE_MINUTES):
        return replace(decision, reasons=("invalid_candles",))
    if not (
        _session_complete(primary, FIFTEEN_MINUTES, opening, as_of)
        and _session_complete(confirmation, FIVE_MINUTES, opening, as_of)
    ):
        return replace(decision, reasons=("missing_session_candles",))

    primary_close = primary[-1].time + FIFTEEN_MINUTES
    swings = confirmed_swings(primary, period=FIFTEEN_MINUTES, as_of=primary_close)
    regime = classify_structure(swings)
    decision = replace(decision, regime=regime, confirmed_at=primary_close)
    if len(primary) < _WARMUP_BARS:
        return replace(decision, reasons=("insufficient_warmup",))

    return _score_setup(decision, primary, _visible(confirmation, FIVE_MINUTES, primary_close),
                        opening, swings, config)


def _score_setup(
    decision: TechnicalDecision, primary: Sequence[Candle], confirmation: Sequence[Candle],
    opening: datetime, swings: Sequence[Swing], config: SignalConfig,
) -> TechnicalDecision:
    previous, current = primary[-2:]
    entry = current.close
    closes = [candle.close for candle in primary]
    volatility = atr(primary)
    valid_volatility = config.min_atr_fraction <= volatility / entry <= config.max_atr_fraction
    buffer = config.breakout_atr * volatility
    ema_spread = ema(closes, 20) - ema(closes, 50)
    momentum = rsi(closes)
    ha = heikin_ashi_bodies(primary)
    opening_range = [candle for candle in primary if opening <= candle.time < opening + 2 * FIFTEEN_MINUTES]
    indices = {candle.time: index for index, candle in enumerate(primary)}
    highs = [swing for swing in swings if swing.kind == "high"]
    lows = [swing for swing in swings if swing.kind == "low"]

    def assess(side: int, pivots: Sequence[Swing], regime: MarketRegime) -> tuple[Evidence, float | None, bool]:
        line = _project_line(pivots, indices, len(primary) - 1)
        confirms = _five_minute_confirms(confirmation, side)
        evidence = _evidence(
            side, structure=decision.regime == regime, trendline=line is not None and side * (entry - line) > buffer,
            candles=candle_points(previous, current, side), five_minute=confirms,
            ema_spread=ema_spread, momentum=momentum, ha=ha, volatility=valid_volatility,
        )
        return evidence, line, confirms

    bullish, resistance, confirms_bull = assess(1, highs, "Bullish")
    bearish, support, confirms_bear = assess(-1, lows, "Bearish")
    decision = replace(decision, bullish=bullish, bearish=bearish)
    if decision.regime not in ("Bullish", "Bearish"):
        return replace(decision, reasons=("uncertain_structure",))

    if decision.regime == "Bullish":
        side, evidence, other, line, confirms = 1, bullish, bearish, resistance, confirms_bull
        opening_level = max(candle.high for candle in opening_range)
        opposing, protect = highs, lows
    else:
        side, evidence, other, line, confirms = -1, bearish, bullish, support, confirms_bear
        opening_level = min(candle.low for candle in opening_range)
        opposing, protect = lows, highs

    if not valid_volatility:
        return replace(decision, reasons=("volatility_out_of_bounds",))
    if not confirms or side * ema_spread < 0:
        return replace(decision, reasons=("timeframe_conflict",))
    if side * (entry - opening_level) <= buffer:
        return replace(decision, reasons=("opening_range_intact",))
    if line is None or not evidence.trendline:
        return replace(decision, reasons=("trendline_intact",))
    trigger = side * max(side * line, side * opening_level)
    if config.require_retest and not _retested(
        primary, side=side, pivots=opposing, indices=indices, opening_level=opening_level,
        trigger=trigger, buffer=buffer, config=config,
    ):
        return replace(decision, reasons=("retest_pending",))
    if evidence.score - other.score < config.minimum_margin:
        return replace(decision, reasons=("directional_margin_too_small",))
    if evidence.score < config.threshold:
        return replace(decision, reasons=("evidence_below_threshold",))

    plan = _spot_levels(
        entry, side, protect=protect, opposing=opposing,
        invalidation_buffer=config.invalidation_atr * volatility, cluster_width=_LEVEL_CLUSTER_ATR * volatility,
    )
    if plan is None:
        return replace(decision, reasons=("missing_spot_levels",))
    anchor, levels = plan
    if levels.reward_risk < config.minimum_reward_risk:
        return replace(decision, levels=levels, reasons=("insufficient_reward_risk",))

    bias = "BULLISH" if side == 1 else "BEARISH"
    setup_id = f"NIFTY50:{opening.astimezone(IST).date()}:{bias}:{anchor.time.astimezone(UTC).isoformat()}"
    return replace(decision, bias=bias, levels=levels, setup_id=setup_id,
                   reasons=("confirmed_structure", "opening_range_breakout", "trendline_breakout", "five_minute_confirmed"))


def gate_alert(
    decision: TechnicalDecision, *, eligible_side: OptionSide | None, quote_time: datetime | None,
    state: AlertState = AlertState(), config: SignalConfig = DEFAULT_CONFIG,
) -> AlertGate:
    """Preview eligibility for a contract already accepted by the option ranker.

    Callers restore state from emitted alerts and adopt next_state only after an alert
    is committed. Use the same cutoff for the technical evaluation and quote selection.
    """
    if decision.setup_id is None or decision.option_side is None or decision.levels is None:
        return AlertGate("technical_wait")
    if eligible_side != decision.option_side or quote_time is None:
        return AlertGate("no_eligible_contract")
    if quote_time.utcoffset() is None or not timedelta(0) <= decision.as_of - quote_time <= config.quote_max_age:
        return AlertGate("stale_or_future_quote")
    if decision.setup_id in state.emitted_setup_ids:
        return AlertGate("duplicate_setup")
    if state.last_alert_at is not None and decision.as_of - state.last_alert_at < config.cooldown:
        return AlertGate("alert_cooldown")
    return AlertGate("eligible", AlertState(state.emitted_setup_ids | {decision.setup_id}, decision.as_of))
