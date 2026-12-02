from dataclasses import replace
from datetime import date, timedelta
from itertools import pairwise

import pytest

from backend.market import IST, MINUTE, session_bounds
from backend.models import Candle
from backend.signal_engine import (
    DEFAULT_CONFIG, FIVE_MINUTES, FIFTEEN_MINUTES, AlertState, TechnicalDecision, evaluate, gate_alert,
)

DAY = date(2026, 12, 2)
OPENING, _ = session_bounds(DAY)
BASE = 25000
WARMUP = [*range(30, 35), 190, *range(36, 55)]
STRUCTURE = [60, 65, 78, 73, 68, 64, 72, 75, 81, 76, 69, 67, 72, 78, 84, 80, 73, 70, 74, 76, 77, 79, 80, 82, 82]


def session(day, closes):
    opening, _ = session_bounds(day)
    candles = []
    previous = closes[0]
    for index, close in enumerate(closes):
        candles.append(Candle(
            time=opening + index * FIFTEEN_MINUTES, open=BASE + previous,
            high=BASE + max(previous, close) + 1, low=BASE + min(previous, close) - 1,
            close=BASE + close, closed=True,
        ))
        previous = close
    return candles


def minutes(candles):
    confirmation = []
    for candle in candles:
        step = (candle.close - candle.open) / 3
        prices = [candle.open, candle.open + step, candle.close - step, candle.close]
        for index, (opening, close) in enumerate(pairwise(prices)):
            confirmation.append(Candle(
                time=candle.time + index * FIVE_MINUTES, open=opening, close=close,
                high=candle.high if index == 0 else max(opening, close),
                low=candle.low if index == 0 else min(opening, close), closed=candle.closed,
            ))
    return confirmation


def inputs(*closes):
    warmup = session(DAY - 2 * timedelta(days=1), WARMUP)
    structure = session(DAY - timedelta(days=1), STRUCTURE)
    # Give selected pivots strict extremes instead of equal highs/lows across a reversal.
    for index in (2, 8, 14):
        structure[index].high += 1
    for index in (5, 11, 17):
        structure[index].low -= 1
    warmup[5].high += 1
    return warmup + structure + session(DAY, closes or (80, 83, 96, 98))


def mirrored(candles):
    return [Candle(
        time=candle.time, open=2 * BASE - candle.open, high=2 * BASE - candle.low,
        low=2 * BASE - candle.high, close=2 * BASE - candle.close, closed=candle.closed,
    ) for candle in candles]


def decide(primary, *, as_of=OPENING + 3 * FIFTEEN_MINUTES, confirmation=None, **kwargs):
    if confirmation is None:
        confirmation = minutes(primary)
    return evaluate(primary, confirmation, as_of=as_of, feed_stale=kwargs.pop("feed_stale", False), **kwargs)


@pytest.mark.parametrize(("bias", "option_side", "side"), [("BULLISH", "CE", 1), ("BEARISH", "PE", -1)])
def test_strong_breakouts_return_direction_and_raw_spot_levels(bias, option_side, side):
    primary = inputs()
    if side == -1:
        primary = mirrored(primary)
    decision = decide(primary)
    assert decision.bias == bias, decision
    assert decision.option_side == option_side
    assert decision.confirmed_at == OPENING + 45 * MINUTE
    winning = decision.bullish if side == 1 else decision.bearish
    opposing = decision.bearish if side == 1 else decision.bullish
    assert (winning.structure, winning.trendline, winning.candles, winning.timeframe) == (25, 20, 10, 15)
    assert winning.score == decision.evidence_score >= 75
    assert winning.score - opposing.score >= 15
    assert decision.reasons == (
        "confirmed_structure", "opening_range_breakout", "trendline_breakout", "five_minute_confirmed",
    )
    levels = decision.levels
    assert levels.entry == BASE + side * 96
    assert side * (BASE + side * 68 - levels.invalidation) > 0
    assert levels.target == BASE + side * 192
    assert levels.reward_risk == pytest.approx(
        (levels.target - levels.entry) / (levels.entry - levels.invalidation),
    )
    assert levels.reward_risk > 1.5


def test_same_setup_does_not_repaint_when_later_or_forming_bars_are_supplied():
    primary = inputs()
    confirmation = minutes(primary)
    now = OPENING + 45 * MINUTE
    cut = decide(primary[:-1], confirmation=confirmation[:-3], as_of=now)
    assert cut.bias == "BULLISH"
    assert cut == decide(primary, confirmation=confirmation, as_of=now.astimezone(IST))

    primary[-1].closed = False
    next_five = confirmation[-3]
    next_five.close, next_five.open = next_five.open, next_five.close
    intrabar = decide(primary, confirmation=confirmation, as_of=now + FIVE_MINUTES)
    assert replace(intrabar, as_of=now) == cut

    primary[-1].closed = True
    later = decide(primary, as_of=now + FIFTEEN_MINUTES)
    assert later.bias == "BULLISH"
    assert later.setup_id == cut.setup_id
    assert later.levels.entry != cut.levels.entry


def test_cutoffs_gaps_staleness_invalid_inputs_and_warmup_all_wait():
    primary = inputs()
    confirmation = minutes(primary)
    cases = [
        (decide(primary, as_of=OPENING + 30 * MINUTE - timedelta(microseconds=1)), "outside_signal_window"),
        (decide(primary, as_of=OPENING + 6 * 60 * MINUTE + timedelta(microseconds=1)), "outside_signal_window"),
        (decide(primary, as_of=OPENING + 6 * 60 * MINUTE), "missing_session_candles"),
        (decide(primary, feed_stale=True), "stale_feed"),
        (decide(primary[:-2] + primary[-1:]), "missing_session_candles"),
        (decide(primary, confirmation=confirmation[:-4] + confirmation[-3:]), "missing_session_candles"),
        (decide(primary[-4:]), "insufficient_warmup"),
        (decide(primary[:1] + primary), "invalid_candles"),
        (decide(primary[:1] + primary[2:]), "invalid_candles"),
        (decide(primary, confirmation=confirmation[::-1]), "invalid_candles"),
    ]
    for decision, reason in cases:
        assert (decision.bias, decision.reasons, decision.option_side, decision.setup_id) == ("WAIT", (reason,), None, None)
    assert cases[2][0].evidence_score is None
    opening_boundary = decide(primary, as_of=OPENING + 30 * MINUTE)
    assert opening_boundary.confirmed_at == OPENING + 30 * MINUTE
    assert opening_boundary.bias == "WAIT"
    with pytest.raises(ValueError, match="timezone"):
        decide(primary, as_of=OPENING.replace(tzinfo=None))

    primary[-2].high -= 100
    assert decide(primary).reasons == ("invalid_candles",)
    primary = inputs()
    primary[-2].time += MINUTE
    assert decide(primary).reasons == ("invalid_candles",)


def test_technical_hard_gates_use_as_of_inputs_and_expose_both_scores():
    primary = inputs()
    confirmation = minutes(primary)
    last = confirmation[-4]
    last.open, last.close = last.close, last.open
    assert decide(primary, confirmation=confirmation).reasons == ("timeframe_conflict",)
    quiet_market = replace(DEFAULT_CONFIG, min_atr_fraction=0.0001)
    assert decide(inputs(80, 83, 83.1), config=quiet_market).reasons == ("opening_range_intact",)
    assert decide(inputs(80, 83, 88)).reasons == ("trendline_intact",)
    assert decide(primary, config=replace(DEFAULT_CONFIG, require_retest=True)).reasons == ("retest_pending",)
    assert decide(primary, config=replace(DEFAULT_CONFIG, minimum_margin=100)).reasons == ("directional_margin_too_small",)
    assert decide(primary, config=replace(DEFAULT_CONFIG, threshold=100)).reasons == ("evidence_below_threshold",)
    assert decide(primary, config=replace(DEFAULT_CONFIG, min_atr_fraction=0.01)).reasons == ("volatility_out_of_bounds",)

    risk_rejected = decide(primary, config=replace(DEFAULT_CONFIG, minimum_reward_risk=5))
    assert risk_rejected.bias == "WAIT"
    assert risk_rejected.reasons == ("insufficient_reward_risk",)
    assert risk_rejected.levels.reward_risk < 5
    assert risk_rejected.evidence_score >= 75

    no_target = decide(inputs(80, 83, 195))
    assert no_target.reasons == ("missing_spot_levels",)
    assert no_target.levels is None

    primary[33].high += 8
    sideways = decide(primary)
    assert sideways.regime == "Range-bound"
    assert sideways.reasons == ("uncertain_structure",)


def test_retest_requires_a_previous_breakout_and_touch_of_the_current_trigger():
    primary = inputs()
    config = replace(DEFAULT_CONFIG, require_retest=True)
    cutoff = OPENING + 4 * FIFTEEN_MINUTES
    assert decide(primary, as_of=cutoff, config=config).reasons == ("retest_pending",)
    primary[-1].low = BASE + 93
    assert decide(primary, as_of=cutoff, config=config).bias == "BULLISH"
    primary[-1].low = BASE + 90
    assert decide(primary, as_of=cutoff, config=config).reasons == ("retest_pending",)


def test_opening_range_and_prior_pivot_clusters_are_price_barriers():
    primary = inputs()
    primary[-4].high = BASE + 99
    assert decide(primary).reasons == ("opening_range_intact",)

    primary = inputs()
    warmup = [*WARMUP]
    warmup[5], warmup[12] = 94.4, 94
    primary[:25] = session(DAY - 2 * timedelta(days=1), warmup)
    primary[5].high = BASE + 96.4
    primary[12].high = BASE + 96
    decision = decide(primary)
    assert (decision.bias, decision.reasons) == ("WAIT", ("missing_spot_levels",))


@pytest.mark.parametrize(
    "overrides",
    [
        {"threshold": 101}, {"breakout_atr": float("nan")}, {"minimum_reward_risk": 0},
        {"max_atr_fraction": 0}, {"cooldown": -MINUTE}, {"quote_max_age": -MINUTE},
    ],
)
def test_config_rejects_invalid_hard_gate_settings(overrides):
    with pytest.raises(ValueError):
        replace(DEFAULT_CONFIG, **overrides)


def test_alert_gate_requires_a_fresh_eligible_contract_before_consuming_setup_state():
    setup = decide(inputs())
    now = setup.as_of
    empty_state = AlertState()

    def alert(decision=setup, side="CE", quote=now, state=empty_state):
        return gate_alert(decision, eligible_side=side, quote_time=quote, state=state)

    for gate, reason in [
        (alert(TechnicalDecision(now)), "technical_wait"),
        (alert(side="PE"), "no_eligible_contract"),
        (alert(quote=None), "no_eligible_contract"),
        (alert(quote=now + timedelta(microseconds=1)), "stale_or_future_quote"),
        (alert(quote=now.replace(tzinfo=None)), "stale_or_future_quote"),
        (alert(quote=now - timedelta(seconds=5, microseconds=1)), "stale_or_future_quote"),
    ]:
        assert not gate.allowed
        assert gate.reason == reason
        assert gate.next_state is None

    fired = alert(quote=now - timedelta(seconds=5))
    assert fired.allowed
    assert fired.reason == "eligible"
    assert fired.next_state == AlertState(frozenset({setup.setup_id}), now)
    assert empty_state == AlertState()
    next_close = now + FIFTEEN_MINUTES
    assert alert(replace(setup, as_of=next_close), quote=next_close, state=fired.next_state).reason == "duplicate_setup"
    inside_cooldown = next_close - timedelta(microseconds=1)
    new_setup = replace(setup, setup_id="different_confirmed_swing", as_of=inside_cooldown)
    assert alert(new_setup, quote=inside_cooldown, state=fired.next_state).reason == "alert_cooldown"
    assert alert(replace(new_setup, as_of=next_close), quote=next_close, state=fired.next_state).allowed
