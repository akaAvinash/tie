from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from backend.market import Instrument, session_bounds
from backend.options import OptionQuote, RankingConfig, SpotSetup, rank_options

AS_OF = datetime(2026, 12, 2, 5, tzinfo=UTC)
EXPIRY = date(2026, 12, 8)
CE = Instrument("NFO:NIFTY26D0824100CE", 101, 65, EXPIRY, 24100, "CE")
PE = Instrument("NFO:NIFTY26D0823900PE", 102, 65, EXPIRY, 23900, "PE")
BULLISH = SpotSetup("BUY_CE", 24000, 24750, 23930)
BEARISH = SpotSetup("BUY_PE", 24000, 23250, 24070)


def make_quote(instrument=CE, **changes):
    return replace(
        OptionQuote(instrument, AS_OF - timedelta(seconds=2), AS_OF, 179.5, 180.5, 650, 650, 6500, 6500),
        **changes,
    )


@pytest.mark.parametrize(("setup", "expected", "delta_sign"), [(BULLISH, CE, 1), (BEARISH, PE, -1)])
def test_ranks_direction_from_master_and_prices_exits(setup, expected, delta_sign):
    ranked = rank_options(setup, [make_quote(PE), make_quote(CE)], as_of=AS_OF)
    assert ranked.direction == setup.direction
    assert ranked.reason is None
    candidate, = ranked.candidates
    assert candidate.instrument == expected
    assert candidate.contract.symbol == expected.symbol.removeprefix("NFO:")
    assert candidate.contract.expiry == EXPIRY
    assert candidate.contract.quote_time == AS_OF - timedelta(seconds=2)
    assert candidate.entry == candidate.contract.ask == 180.5
    assert candidate.contract.bid == 179.5
    assert 0.30 < delta_sign * candidate.contract.delta < 0.55
    assert 0.15 < candidate.implied_volatility < 0.25
    assert candidate.theta_per_day < 0
    assert 0 < candidate.stop < candidate.entry < candidate.target
    assert candidate.reward_risk == pytest.approx((candidate.target - candidate.entry) / (candidate.entry - candidate.stop))
    assert 0 < candidate.contract.score <= 100


def test_pricing_matches_reference_values_and_elapses_time():
    quote = make_quote()
    candidate, = rank_options(BULLISH, [quote], as_of=AS_OF).candidates
    # In the zero-carry model CDF(d1) is the call delta. Reference captures
    # midpoint 180.00 over 6 days 5 hours at 24,000 spot and 24,100 strike.
    assert candidate.implied_volatility == pytest.approx(0.181010728576, rel=1e-6)
    assert candidate.contract.delta == pytest.approx(0.434736022399, rel=1e-6)

    adjusted_delta, = rank_options(
        BULLISH, [quote], as_of=AS_OF, config=RankingConfig(preferred_abs_delta=(0.50, 0.65)),
    ).candidates
    assert adjusted_delta.contract.score < candidate.contract.score

    delayed, = rank_options(
        BULLISH, [quote], as_of=AS_OF, config=RankingConfig(scenario_delay=timedelta(days=1)),
    ).candidates
    assert delayed.target < candidate.target
    assert delayed.stop < candidate.stop
    with_cost, = rank_options(
        BULLISH, [quote], as_of=AS_OF, config=RankingConfig(round_trip_cost=2),
    ).candidates
    assert with_cost.target == candidate.target
    assert with_cost.stop == candidate.stop
    assert with_cost.reward_risk == pytest.approx((candidate.target - candidate.entry - 2) / (candidate.entry - candidate.stop + 2))


def test_sorts_by_score_and_breaks_ties_stably():
    low_interest = make_quote(open_interest=2500)
    other = make_quote(replace(CE, symbol="NFO:NIFTY26DEC24100CE", token=200))
    third = make_quote(replace(CE, symbol="NFO:NIFTY26D0924100CE", token=201))
    for quotes in ([low_interest, other, third], [third, other, low_interest]):
        ranked = rank_options(BULLISH, quotes, as_of=AS_OF)
        assert [candidate.instrument.token for candidate in ranked.candidates] == [201, 200, 101]
        assert ranked.candidates[0].contract.score > ranked.candidates[-1].contract.score


@pytest.mark.parametrize("changes", [
    {"bid": None}, {"ask": None}, {"bid": 0}, {"ask": float("inf")}, {"bid": 181},
    {"bid": 175}, {"bid_quantity": 64}, {"ask_quantity": None}, {"ask_quantity": True},
    {"volume": 649}, {"open_interest": 649}, {"bid": 20000, "ask": 20200},
    {"time": AS_OF - timedelta(seconds=5, microseconds=1)},
    {"time": AS_OF.replace(tzinfo=None)},
    {"available_at": AS_OF.replace(tzinfo=None)},
    {"available_at": AS_OF + timedelta(microseconds=1)},
    {"time": AS_OF + timedelta(microseconds=1)},
])
def test_no_candidate_for_unusable_quotes(changes):
    ranked = rank_options(BULLISH, [make_quote(**changes)], as_of=AS_OF)
    assert ranked.direction == "WAIT"
    assert ranked.candidates == ()
    assert ranked.reason == "no_eligible_option"


@pytest.mark.parametrize("changes", [
    {"symbol": "NFO:BANKNIFTY26D0824100CE"},
    {"symbol": "NFO:NIFTY26D0824100PE"},
    {"token": 0},
    {"lot_size": 0},
    {"expiry": None},
    {"expiry": date(2026, 12, 1)},
    {"expiry": date(2026, 12, 29)},
    {"strike": None},
    {"strike": float("nan")},
    {"strike": 24000},
    {"strike": 23950},
    {"strike": 24250},
])
def test_no_candidate_for_unusable_or_outside_contracts(changes):
    quote = make_quote(replace(CE, **changes))
    assert rank_options(BULLISH, [quote], as_of=AS_OF).direction == "WAIT"


def test_freshness_boundary_and_expiry_horizon():
    edge = make_quote(time=AS_OF - timedelta(seconds=5))
    assert rank_options(BULLISH, [edge], as_of=AS_OF).direction == "BUY_CE"
    cutoff = session_bounds(EXPIRY)[1] - timedelta(minutes=30)
    quote = make_quote(time=cutoff, available_at=cutoff)
    assert rank_options(BULLISH, [quote], as_of=cutoff).direction == "WAIT"


def test_latest_visible_update_controls_eligibility():
    good = make_quote(available_at=AS_OF - timedelta(seconds=1))
    missing_depth = make_quote(time=AS_OF, ask_quantity=None)
    unreceived = make_quote(time=AS_OF, available_at=AS_OF + timedelta(microseconds=1))
    assert rank_options(BULLISH, [good, unreceived, good], as_of=AS_OF).direction == "BUY_CE"
    assert rank_options(BULLISH, [missing_depth, good, unreceived], as_of=AS_OF).direction == "WAIT"
    conflict = replace(good, ask=180)
    for quotes in ([good, conflict], [conflict, good]):
        assert rank_options(BULLISH, quotes, as_of=AS_OF).direction == "WAIT"
    assert rank_options(BULLISH, [good, conflict, make_quote(time=AS_OF)], as_of=AS_OF).direction == "BUY_CE"


@pytest.mark.parametrize("setup", [
    SpotSetup("BUY_CE"), SpotSetup("BUY_PE", 24000, 24100, 23900),
    replace(BULLISH, invalidation=float("nan")), replace(BULLISH, target=24000),
])
def test_invalid_spot_levels_return_wait(setup):
    assert rank_options(setup, [make_quote()], as_of=AS_OF).reason == "invalid_spot_levels"


def test_wait_empty_as_of_and_risk_gates():
    assert rank_options(SpotSetup("WAIT"), [make_quote()], as_of=AS_OF).reason == "spot_wait"
    assert rank_options(BULLISH, [], as_of=AS_OF).reason == "no_eligible_option"
    assert rank_options(replace(BULLISH, target=24001), [make_quote()], as_of=AS_OF).direction == "WAIT"
    assert rank_options(replace(BULLISH, target=24050), [make_quote()], as_of=AS_OF).direction == "WAIT"
    assert rank_options(
        BULLISH, [make_quote()], as_of=AS_OF, config=RankingConfig(round_trip_cost=1000),
    ).direction == "WAIT"
    with pytest.raises(ValueError, match="timezone-aware"):
        rank_options(BULLISH, [], as_of=AS_OF.replace(tzinfo=None))


@pytest.mark.parametrize("changes", [
    {"max_quote_age": timedelta(0)}, {"scenario_delay": timedelta(0)}, {"max_time_to_expiry": timedelta(minutes=5)},
    {"max_spread_fraction": 0.0}, {"max_otm_fraction": float("nan")}, {"min_depth_lots": 0},
    {"min_volume_lots": True}, {"min_reward_risk": float("inf")}, {"min_reward_risk": 0},
    {"preferred_abs_delta": (0.6, 0.3)}, {"round_trip_cost": -1}, {"round_trip_cost": float("nan")},
])
def test_invalid_ranking_configuration(changes):
    with pytest.raises(ValueError, match="Invalid option ranking configuration"):
        RankingConfig(**changes)
