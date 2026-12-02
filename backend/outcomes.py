"""Evaluate option outcomes as of a cutoff using executable bid evidence.

The caller supplies the same contract identity and immutable premium levels
used at entry. A captured bid bar covers [start, end), with high and low
computed from valid bids for that option. Replay callers explicitly mark
unavailable history. Live callers should finalize and persist the first
terminal result against the signal ID after their data watermark. Checking
later data for a finalized signal would revise the original observation.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal

from .market import Instrument, session_bounds
from .options import OptionQuote

OutcomeStatus = Literal["pending", "target_first", "stop_first", "expired", "ambiguous", "unavailable"]


@dataclass(frozen=True, slots=True)
class TrackedOption:
    instrument: Instrument
    entered_at: datetime
    stop: float
    target: float


@dataclass(frozen=True, slots=True)
class BidBar:
    instrument: Instrument
    start: datetime
    end: datetime
    available_at: datetime
    low: float
    high: float


@dataclass(frozen=True, slots=True)
class OptionOutcome:
    status: OutcomeStatus
    evaluated_at: datetime
    evidence_start: datetime | None = None
    evidence_end: datetime | None = None


@dataclass(frozen=True, slots=True)
class _BidRange:
    start: datetime
    end: datetime
    low: float
    high: float


def evaluate_outcome(
    option: TrackedOption,
    observations: Iterable[OptionQuote | BidBar],
    *,
    as_of: datetime,
    data_available: bool = True,
) -> OptionOutcome:
    """Resolve the earliest provable hit using evidence visible by as_of.

    The evidence times bound the possible first hit. At expiry, a history
    with no usable bid evidence yields unavailable.
    """
    expiry_date = option.instrument.expiry
    if (
        as_of.utcoffset() is None or option.entered_at.utcoffset() is None
        or expiry_date is None or option.instrument.lot_size < 1
        or not all(isfinite(level) for level in (option.stop, option.target))
        or not 0 < option.stop < option.target
        or as_of < option.entered_at
    ):
        raise ValueError("Invalid option outcome window or premium levels.")
    expiry = session_bounds(expiry_date)[1]
    if option.entered_at >= expiry:
        raise ValueError("Option entry must precede expiry.")
    if not data_available:
        return OptionOutcome("unavailable", as_of)

    bids = []
    for observation in observations:
        if observation.instrument == option.instrument:
            bid = _usable_bid(observation, option.entered_at, as_of, expiry)
            if bid is not None:
                bids.append(bid)
    hits = [bid for bid in bids if bid.high >= option.target or bid.low <= option.stop]
    if hits:
        first_end = min(bid.end for bid in hits)
        # A bar ending at the earliest upper bound hit before that boundary.
        bar_ends_first = any(bid.start < bid.end == first_end for bid in hits)
        first_hits = [
            bid for bid in hits
            if bid.start < first_end or (not bar_ends_first and bid.start == first_end)
        ]
        target = any(bid.high >= option.target for bid in first_hits)
        stop = any(bid.low <= option.stop for bid in first_hits)
        status: OutcomeStatus = "target_first" if target else "stop_first"
        if target and stop:
            status = "ambiguous"
        return OptionOutcome(status, as_of, min(bid.start for bid in first_hits), first_end)
    if as_of < expiry:
        return OptionOutcome("pending", as_of)
    return OptionOutcome("expired" if bids else "unavailable", as_of)


def _usable_bid(
    observation: OptionQuote | BidBar, entered_at: datetime, as_of: datetime, expiry: datetime,
) -> _BidRange | None:
    if isinstance(observation, OptionQuote):
        start = end = observation.time
        bid, ask, quantity = observation.bid, observation.ask, observation.bid_quantity
        if (
            bid is None or (ask is not None and (not isfinite(ask) or ask < bid))
            or type(quantity) is not int or quantity < observation.instrument.lot_size
            or end.utcoffset() is None or end >= expiry
        ):
            return None
        low = high = bid
    else:
        start, end = observation.start, observation.end
        if start.utcoffset() is None or end.utcoffset() is None or not start < end <= expiry:
            return None
        low, high = observation.low, observation.high

    if (
        observation.available_at.utcoffset() is None
        or not entered_at < start <= end <= observation.available_at <= as_of
        or not (isfinite(low) and isfinite(high) and 0 < low <= high)
    ):
        return None
    return _BidRange(start, end, low, high)
