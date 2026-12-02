from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from backend.market import Instrument, session_bounds
from backend.options import OptionQuote, SpotSetup, rank_options
from backend.outcomes import BidBar, TrackedOption, evaluate_outcome

EXPIRY_DATE = date(2026, 12, 8)
EXPIRY = session_bounds(EXPIRY_DATE)[1]
ENTRY = datetime(2026, 12, 2, 5, tzinfo=UTC)
AFTER = ENTRY + timedelta(minutes=10)
INSTRUMENT = Instrument("NFO:NIFTY26D0824100CE", 101, 65, EXPIRY_DATE, 24100, "CE")
TRACKED = TrackedOption(INSTRUMENT, ENTRY, 100, 200)


def quote(offset, bid, *, delay=0):
    time = ENTRY + timedelta(seconds=offset)
    return OptionQuote(INSTRUMENT, time, time + timedelta(seconds=delay), bid, bid + 1, 65, 65, None, None)


def bar(start, end, low, high, *, delay=0):
    close = ENTRY + timedelta(seconds=end)
    return BidBar(INSTRUMENT, ENTRY + timedelta(seconds=start), close, close + timedelta(seconds=delay), low, high)


def test_ranking_levels_feed_objective_outcome():
    initial_quote = replace(quote(0, 180), volume=6500, open_interest=6500)
    setup = SpotSetup("BUY_CE", 24000, 24750, 23930)
    candidate, = rank_options(setup, [initial_quote], as_of=ENTRY).candidates
    option = TrackedOption(candidate.instrument, ENTRY, candidate.stop, candidate.target)
    assert evaluate_outcome(option, [initial_quote], as_of=ENTRY).status == "pending"
    hit = quote(1, candidate.target)
    assert evaluate_outcome(option, [initial_quote, hit], as_of=AFTER).status == "target_first"


def test_first_target_bid_wins_regardless_of_input_order():
    target = quote(2, 200)
    result = evaluate_outcome(TRACKED, [quote(3, 100), target, quote(1, 150)], as_of=AFTER)
    assert result.status == "target_first"
    assert result.evaluated_at == AFTER
    assert result.evidence_start == result.evidence_end == target.time


def test_stop_and_target_require_bid_levels_and_ignore_later_observations():
    ask_only_hit = replace(quote(1, 199), ask=201)
    stop = replace(quote(3, 100), ask=None)
    assert evaluate_outcome(TRACKED, [ask_only_hit, stop], as_of=ask_only_hit.time).status == "pending"
    result = evaluate_outcome(TRACKED, [quote(4, 205), ask_only_hit, stop], as_of=AFTER)
    assert result.status == "stop_first"
    assert result.evidence_end == stop.time


@pytest.mark.parametrize("observations", [
    [bar(1, 4, 99, 205)],
    [quote(2, 99), quote(2, 205)],
    [quote(3, 99), bar(1, 4, 105, 205)],
    [quote(1, 99), bar(1, 4, 105, 205)],
    [bar(1, 4, 99, 150), bar(3, 7, 150, 205)],
])
def test_ambiguous_when_order_cannot_be_established(observations):
    assert evaluate_outcome(TRACKED, observations, as_of=AFTER).status == "ambiguous"


def test_exclusive_bar_end_does_not_overlap_next_quote_or_bar():
    stop = bar(1, 4, 99, 150)
    result = evaluate_outcome(TRACKED, [quote(4, 200), stop, bar(4, 7, 150, 200)], as_of=AFTER)
    assert result.status == "stop_first"
    assert (result.evidence_start, result.evidence_end) == (stop.start, stop.end)


def test_replay_cutoff_respects_availability_and_is_prefix_invariant():
    late_quote = quote(1, 99, delay=7)
    late_bar = bar(2, 4, 105, 203, delay=2)
    normal = quote(2, 150)
    cutoff = ENTRY + timedelta(seconds=5)
    prefix = evaluate_outcome(TRACKED, [normal], as_of=cutoff)
    full = evaluate_outcome(TRACKED, [late_quote, late_bar, normal, quote(10, 200)], as_of=cutoff)
    assert prefix == full
    assert prefix.status == "pending"
    assert evaluate_outcome(TRACKED, [late_bar], as_of=late_bar.available_at).status == "target_first"
    assert evaluate_outcome(TRACKED, [late_quote], as_of=late_quote.available_at).status == "stop_first"


def test_pending_expired_and_unavailable_are_distinct():
    before_expiry = EXPIRY - timedelta(microseconds=1)
    neutral = quote(4, 150)
    assert evaluate_outcome(TRACKED, [neutral], as_of=before_expiry).status == "pending"
    assert evaluate_outcome(TRACKED, [neutral], as_of=EXPIRY).status == "expired"
    assert evaluate_outcome(TRACKED, [], as_of=EXPIRY).status == "unavailable"
    assert evaluate_outcome(TRACKED, [quote(3, 205)], as_of=AFTER, data_available=False).status == "unavailable"


def test_expiry_is_exclusive_for_quote_but_accepts_closed_bid_bar_through_expiry():
    one_second = timedelta(seconds=1)
    final_bar = BidBar(INSTRUMENT, EXPIRY - one_second, EXPIRY, EXPIRY, 150, 200)
    at_expiry = replace(quote(1, 99), time=EXPIRY, available_at=EXPIRY)
    late_bar = replace(final_bar, end=EXPIRY + one_second, available_at=EXPIRY + one_second)
    result = evaluate_outcome(TRACKED, [at_expiry, late_bar, final_bar], as_of=EXPIRY + one_second)
    assert result.status == "target_first"
    assert result.evidence_end == EXPIRY


def test_ignores_wrong_instrument_pre_entry_and_invalid_observations():
    crossed = replace(quote(1, 201), ask=200)
    no_bid = replace(quote(1, 201), bid=None)
    invalid_ask = replace(quote(1, 201), ask=float("inf"))
    insufficient_bid_quantity = replace(quote(1, 201), bid_quantity=64)
    unknown_bid_quantity = replace(quote(1, 201), bid_quantity=None)
    wrong_instrument = replace(quote(1, 201), instrument=replace(INSTRUMENT, token=102))
    naive_quote = replace(quote(1, 201), time=ENTRY.replace(tzinfo=None))
    naive_bar_start = replace(bar(1, 2, 120, 203), start=ENTRY.replace(tzinfo=None))
    naive_bar_end = replace(bar(1, 2, 120, 203), end=ENTRY.replace(tzinfo=None))
    naive_availability = replace(quote(1, 201), available_at=ENTRY.replace(tzinfo=None))
    inverted_bar_range = bar(1, 2, 250, 203)
    inverted_bar_times = bar(2, 1, 150, 203)
    invalid_bid = quote(1, 0)
    invalid_high = bar(1, 2, 80, float("inf"))
    misdated = quote(5, 201, delay=-1)
    result = evaluate_outcome(
        TRACKED,
        [
            crossed, no_bid, invalid_ask, insufficient_bid_quantity, unknown_bid_quantity, wrong_instrument,
            naive_quote, naive_bar_start, naive_bar_end, naive_availability, inverted_bar_range, inverted_bar_times,
            invalid_bid, invalid_high, misdated, quote(0, 99), quote(-1, 99), bar(-1, 2, 99, 201),
        ],
        as_of=AFTER,
    )
    assert result.status == "pending"


@pytest.mark.parametrize("option", [
    replace(TRACKED, stop=0),
    replace(TRACKED, target=float("nan")),
    replace(TRACKED, entered_at=ENTRY.replace(tzinfo=None)),
    replace(TRACKED, entered_at=ENTRY + timedelta(days=1)),
    replace(TRACKED, instrument=replace(INSTRUMENT, expiry=None)),
    replace(TRACKED, instrument=replace(INSTRUMENT, lot_size=0)),
])
def test_invalid_outcome_window(option):
    with pytest.raises(ValueError, match="Invalid option outcome"):
        evaluate_outcome(option, [], as_of=AFTER)


def test_requires_aware_cutoff_and_entry_before_expiry():
    with pytest.raises(ValueError, match="Invalid option outcome"):
        evaluate_outcome(TRACKED, [], as_of=AFTER.replace(tzinfo=None))
    with pytest.raises(ValueError, match="Option entry must precede expiry"):
        evaluate_outcome(replace(TRACKED, entered_at=EXPIRY), [], as_of=EXPIRY)
