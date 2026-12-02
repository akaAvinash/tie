"""Deterministic NIFTY structure computed from candles available at the decision time."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Literal

from .models import Candle, MarketRegime

_SWING_BARS = 2


@dataclass(frozen=True, slots=True)
class Swing:
    kind: Literal["high", "low"]
    time: datetime
    available_at: datetime
    price: float


def confirmed_swings(
    candles: Sequence[Candle], *, period: timedelta, as_of: datetime,
) -> list[Swing]:
    """Find strict extremes in oldest-first candles at their second right-hand close."""
    closed = [candle for candle in candles if candle.closed and candle.time + period <= as_of]
    swings = []
    for index in range(_SWING_BARS, len(closed) - _SWING_BARS):
        window = closed[index - _SWING_BARS:index + _SWING_BARS + 1]
        # Missing bars and overnight gaps cannot confirm an extreme.
        if any(right.time - left.time != period for left, right in pairwise(window)):
            continue
        center = window[_SWING_BARS]
        neighbors = window[:_SWING_BARS] + window[_SWING_BARS + 1:]
        available_at = window[-1].time + period
        if all(center.high > candle.high for candle in neighbors):
            swings.append(Swing("high", center.time, available_at, center.high))
        if all(center.low < candle.low for candle in neighbors):
            swings.append(Swing("low", center.time, available_at, center.low))
    return swings


def classify_structure(swings: Sequence[Swing]) -> MarketRegime:
    highs = [swing.price for swing in swings if swing.kind == "high"]
    lows = [swing.price for swing in swings if swing.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return "Uncertain"
    if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
        return "Bullish"
    if highs[-1] < highs[-2] and lows[-1] < lows[-2]:
        return "Bearish"
    return "Range-bound"
