"""Rank normalized NIFTY option quotes against an as-of spot setup.

Use European Black–Scholes with zero interest and dividend yield, ACT/365
calendar time, and the instrument master's expiry date at 15:30 IST. Invert
the quoted midpoint for IV, then carry that IV and the current absolute
half-spread into both spot scenarios after the configured elapsed time.
Entry is the observed ask. Stop and target are estimated future bids, and
both must be positive. Costs are per premium unit and affect reward/risk.
Outcome tracking uses the estimated bid levels directly. Scores are
heuristics on a 0–100 scale.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import erfc, exp, isfinite, log, pi, sqrt

from .market import Instrument, session_bounds
from .models import Contract, Direction

_YEAR = timedelta(days=365)
_NIFTY_OPTION = re.compile(r"NFO:NIFTY[0-9][A-Z0-9]+(?:CE|PE)")


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """Full-book update. Times are exchange event and local availability times.

    Depth is the quantity at each best price. All quantities and open interest
    are in underlying units, so the instrument master's lot size normalizes them.
    Missing broker fields stay None.
    """

    instrument: Instrument
    time: datetime
    available_at: datetime
    bid: float | None
    ask: float | None
    bid_quantity: int | None
    ask_quantity: int | None
    volume: int | None
    open_interest: int | None


@dataclass(frozen=True, slots=True)
class SpotSetup:
    direction: Direction
    entry: float | None = None
    target: float | None = None
    invalidation: float | None = None


@dataclass(frozen=True, slots=True)
class RankingConfig:
    max_quote_age: timedelta = timedelta(seconds=5)
    scenario_delay: timedelta = timedelta(minutes=30)
    max_time_to_expiry: timedelta = timedelta(days=14)
    max_otm_fraction: float = 0.01
    max_spread_fraction: float = 0.02
    preferred_abs_delta: tuple[float, float] = (0.30, 0.55)
    min_depth_lots: int = 1
    min_volume_lots: int = 10
    min_open_interest_lots: int = 10
    min_reward_risk: float = 1.5
    round_trip_cost: float = 0.0

    def __post_init__(self) -> None:
        if (
            self.max_quote_age <= timedelta(0)
            or not timedelta(0) < self.scenario_delay < self.max_time_to_expiry
            or not all(0 < fraction <= 1 for fraction in (self.max_otm_fraction, self.max_spread_fraction))
            or not 0 < self.preferred_abs_delta[0] <= self.preferred_abs_delta[1] <= 1
            or not all(type(lots) is int and lots > 0 for lots in (
                self.min_depth_lots, self.min_volume_lots, self.min_open_interest_lots,
            ))
            or not isfinite(self.min_reward_risk) or self.min_reward_risk <= 0
            or not isfinite(self.round_trip_cost) or self.round_trip_cost < 0
        ):
            raise ValueError("Invalid option ranking configuration.")


@dataclass(frozen=True, slots=True)
class RankedOption:
    instrument: Instrument
    contract: Contract
    entry: float
    stop: float
    target: float
    implied_volatility: float
    theta_per_day: float
    reward_risk: float


@dataclass(frozen=True, slots=True)
class OptionRanking:
    direction: Direction
    candidates: tuple[RankedOption, ...] = ()
    reason: str | None = None


def rank_options(
    setup: SpotSetup,
    quotes: Iterable[OptionQuote],
    *,
    as_of: datetime,
    config: RankingConfig = RankingConfig(),
) -> OptionRanking:
    """Rank the latest visible quote per token, including invalidating updates."""
    if as_of.utcoffset() is None:
        raise ValueError("Ranking cutoff must be timezone-aware.")
    if setup.direction not in ("BUY_CE", "BUY_PE"):
        return OptionRanking("WAIT", reason="spot_wait")

    spot, spot_target, spot_stop = setup.entry, setup.target, setup.invalidation
    is_call = setup.direction == "BUY_CE"
    if (
        spot is None or spot_target is None or spot_stop is None
        or not all(_positive_price(value) for value in (spot, spot_target, spot_stop))
        or not (spot_stop < spot < spot_target if is_call else spot_target < spot < spot_stop)
    ):
        return OptionRanking("WAIT", reason="invalid_spot_levels")

    candidates = []
    for quote in _latest_quotes(quotes, as_of):
        candidate = _rank_quote(quote, spot, spot_target, spot_stop, is_call, as_of, config)
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        return OptionRanking("WAIT", reason="no_eligible_option")
    candidates.sort(key=lambda option: (
        -option.contract.score, option.contract.expiry,
        abs(option.contract.strike - spot), option.contract.symbol, option.instrument.token,
    ))
    return OptionRanking(setup.direction, tuple(candidates))


def _latest_quotes(quotes: Iterable[OptionQuote], as_of: datetime) -> Iterable[OptionQuote]:
    by_token: dict[int, list[OptionQuote]] = {}
    for quote in quotes:
        if (
            quote.time.utcoffset() is None or quote.available_at.utcoffset() is None
            or not quote.time <= quote.available_at <= as_of
        ):
            continue
        samples = by_token.setdefault(quote.instrument.token, [])
        stamp = (quote.time, quote.available_at)
        if not samples or stamp > (samples[0].time, samples[0].available_at):
            samples[:] = [quote]
        elif stamp == (samples[0].time, samples[0].available_at) and quote != samples[0]:
            samples.append(quote)
    for samples in by_token.values():
        # Conflicting payloads with identical timestamps have no reliable ordering.
        if len(samples) == 1:
            yield samples[0]


def _positive_price(price: float) -> bool:
    return isfinite(price) and price > 0


def _rank_quote(
    quote: OptionQuote,
    spot: float,
    spot_target: float,
    spot_stop: float,
    is_call: bool,
    as_of: datetime,
    config: RankingConfig,
) -> RankedOption | None:
    instrument = quote.instrument
    side = "CE" if is_call else "PE"
    strike = instrument.strike
    if (
        instrument.side != side or not _NIFTY_OPTION.fullmatch(instrument.symbol)
        or not instrument.symbol.endswith(side)
        or instrument.token < 1 or instrument.lot_size < 1 or instrument.expiry is None
        or strike is None or not _positive_price(strike)
        or as_of - quote.time > config.max_quote_age
    ):
        return None
    otm_fraction = ((strike - spot) if is_call else (spot - strike)) / spot
    remaining = session_bounds(instrument.expiry)[1] - as_of
    if not 0 < otm_fraction <= config.max_otm_fraction:
        return None
    if not config.scenario_delay < remaining <= config.max_time_to_expiry:
        return None

    bid, ask = quote.bid, quote.ask
    if bid is None or ask is None or not (_positive_price(bid) and _positive_price(ask) and bid <= ask):
        return None
    spread = ask - bid
    mid = bid + spread / 2
    spread_fraction = spread / mid
    lot = instrument.lot_size
    depth = min(_lot_count(quote.bid_quantity, lot), _lot_count(quote.ask_quantity, lot))
    volume = _lot_count(quote.volume, lot)
    open_interest = _lot_count(quote.open_interest, lot)
    if (
        spread_fraction > config.max_spread_fraction
        or depth < config.min_depth_lots
        or volume < config.min_volume_lots
        or open_interest < config.min_open_interest_lots
    ):
        return None

    years = remaining / _YEAR
    iv = _implied_volatility(mid, spot, strike, years, is_call)
    if iv is None:
        return None
    d1, _ = _normal_terms(spot, strike, years, iv)
    delta = _cdf(d1) - (0 if is_call else 1)
    theta = -spot * exp(-d1 * d1 / 2) * iv / (2 * sqrt(2 * pi * years) * 365)

    scenario_years = (remaining - config.scenario_delay) / _YEAR
    stop = _price(spot_stop, strike, scenario_years, iv, is_call) - spread / 2
    target = _price(spot_target, strike, scenario_years, iv, is_call) - spread / 2
    if not 0 < stop < ask < target:
        return None
    reward_risk = (target - ask - config.round_trip_cost) / (ask - stop + config.round_trip_cost)
    if reward_risk < config.min_reward_risk:
        return None

    delta_min, delta_max = config.preferred_abs_delta
    delta_distance = max(delta_min - abs(delta), abs(delta) - delta_max, 0.0)
    iv_distance = max(0.10 - iv, iv - 0.30, 0.0)
    score = (
        20 * max(0.0, 1 - delta_distance / 0.30)
        + 15 * (min(depth / (5 * config.min_depth_lots), 1)
                + min(volume / (10 * config.min_volume_lots), 1)) / 2
        + 15 * (1 - spread_fraction / config.max_spread_fraction)
        + 15 * min(reward_risk / max(3, config.min_reward_risk), 1)
        + 10 * max(0.0, 1 - abs(theta) / mid)
        + 10 * max(0.0, 1 - iv_distance / 0.30)
        + 10 * min(open_interest / (10 * config.min_open_interest_lots), 1)
        + 5 * min(remaining / timedelta(days=2), 1)
    )
    contract = Contract(
        symbol=instrument.symbol.removeprefix("NFO:"), expiry=instrument.expiry, strike=strike,
        side=side, quote_time=quote.time, bid=bid, ask=ask, delta=delta, score=score,
    )
    return RankedOption(instrument, contract, ask, stop, target, iv, theta, reward_risk)


def _lot_count(quantity: int | None, lot: int) -> float:
    return quantity / lot if type(quantity) is int else 0.0


def _cdf(value: float) -> float:
    return erfc(-value / sqrt(2)) / 2


def _normal_terms(spot: float, strike: float, years: float, iv: float) -> tuple[float, float]:
    scale = iv * sqrt(years)
    d1 = (log(spot) - log(strike) + scale * scale / 2) / scale
    return d1, d1 - scale


def _price(spot: float, strike: float, years: float, iv: float, is_call: bool) -> float:
    d1, d2 = _normal_terms(spot, strike, years, iv)
    if is_call:
        return spot * _cdf(d1) - strike * _cdf(d2)
    return strike * _cdf(-d2) - spot * _cdf(-d1)


def _implied_volatility(mid: float, spot: float, strike: float, years: float, is_call: bool) -> float | None:
    # Annual volatility outside this solvable interval is unsuitable for this model.
    low, high = 0.0001, 3.0
    if not _price(spot, strike, years, low, is_call) < mid < _price(spot, strike, years, high, is_call):
        return None
    for _ in range(48):
        trial = (low + high) / 2
        if _price(spot, strike, years, trial, is_call) < mid:
            low = trial
        else:
            high = trial
    return (low + high) / 2
