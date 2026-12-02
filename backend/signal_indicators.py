"""Price-only indicators used by the closed-candle signal engine."""

from collections.abc import Sequence
from itertools import pairwise

from .models import Candle


def ema(values: Sequence[float], period: int) -> float:
    average = sum(values[:period]) / period
    weight = 2 / (period + 1)
    for value in values[period:]:
        average += (value - average) * weight
    return average


def _wilder(values: Sequence[float], period: int = 14) -> float:
    average = sum(values[:period]) / period
    for value in values[period:]:
        average += (value - average) / period
    return average


def atr(candles: Sequence[Candle]) -> float:
    ranges = [
        max(candle.high - candle.low, abs(candle.high - previous.close), abs(candle.low - previous.close))
        for previous, candle in pairwise(candles)
    ]
    return _wilder(ranges)


def rsi(closes: Sequence[float]) -> float:
    changes = [right - left for left, right in pairwise(closes)]
    gain = _wilder([max(change, 0) for change in changes])
    loss = _wilder([max(-change, 0) for change in changes])
    return 100 * gain / (gain + loss) if gain + loss else 50.0


def heikin_ashi_bodies(candles: Sequence[Candle]) -> tuple[float, float]:
    synthetic_open = (candles[0].open + candles[0].close) / 2
    synthetic_close = synthetic_open
    current_body = 0.0
    for candle in candles:
        previous_body = current_body
        synthetic_open = (synthetic_open + synthetic_close) / 2
        synthetic_close = (candle.open + candle.high + candle.low + candle.close) / 4
        current_body = synthetic_close - synthetic_open
    return previous_body, current_body


def candle_points(previous: Candle, current: Candle, side: int) -> int:
    body = side * (current.close - current.open)
    span = current.high - current.low
    if body <= 0 or span <= 0:
        return 0
    strong_body = body >= 0.55 * span
    engulfing = (
        side * (previous.open - previous.close) > 0
        and side * (previous.close - current.open) >= 0
        and side * (current.close - previous.open) >= 0
    )
    lower_wick = min(current.open, current.close) - current.low
    upper_wick = current.high - max(current.open, current.close)
    rejecting, opposing = (lower_wick, upper_wick) if side == 1 else (upper_wick, lower_wick)
    rejection = rejecting >= 0.45 * span and rejecting > opposing
    return 10 * strong_body + 5 * (engulfing or rejection)
