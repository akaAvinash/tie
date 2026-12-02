from datetime import date, timedelta

import pytest

from backend.market import MINUTE, Bar, session_bounds
from backend.models import Candle
from backend.replay import Replay
from backend.store import Store
from backend.technicals import Swing, classify_structure, confirmed_swings

DAY = date(2026, 12, 2)
OPENING, _ = session_bounds(DAY)
PERIOD = 15 * MINUTE
RISING = [103, 105, 110, 104, 98, 102, 108, 115, 111, 101, 106, 109]
SIDEWAYS = [103, 105, 110, 104, 98, 102, 108, 110, 109, 98, 106, 109]


def make_candles(values, period=PERIOD):
    return [
        Candle(
            time=OPENING + index * period,
            open=price, high=price + 1, low=price - 1, close=price, closed=True,
        )
        for index, price in enumerate(values)
    ]


@pytest.mark.parametrize("period", [5 * MINUTE, PERIOD], ids=["5m", "15m"])
def test_pivot_is_available_at_the_second_confirmation_close_only(period):
    candles = make_candles([100, 102, 109, 104, 103], period)
    confirmation = OPENING + 5 * period
    swing = Swing("high", OPENING + 2 * period, confirmation, 110)
    assert confirmed_swings(candles, period=period, as_of=confirmation - timedelta(microseconds=1)) == []
    assert confirmed_swings(candles, period=period, as_of=confirmation) == [swing]
    candles[-1].closed = False
    assert confirmed_swings(candles, period=period, as_of=confirmation) == []


def test_tied_highs_and_gapped_windows_cannot_confirm_pivots():
    tied = make_candles([100, 102, 109, 109, 103])
    assert not confirmed_swings(tied, period=PERIOD, as_of=OPENING + 5 * PERIOD)
    gapped = make_candles([100, 102, 109, 104, 103, 104])
    gapped.pop(3)
    assert not confirmed_swings(gapped, period=PERIOD, as_of=OPENING + 6 * PERIOD)


@pytest.mark.parametrize(
    ("prices", "expected"),
    [(RISING, "Bullish"), ([300 - price for price in RISING], "Bearish"), (SIDEWAYS, "Range-bound")],
)
def test_regime_agrees_with_confirmed_higher_or_lower_swings(prices, expected):
    candles = make_candles(prices)
    for count in range(len(candles) + 1):
        as_of = OPENING + count * PERIOD
        available = confirmed_swings(candles, period=PERIOD, as_of=as_of)
        assert available == confirmed_swings(candles[:count], period=PERIOD, as_of=as_of)
    assert classify_structure(available) == expected


def test_replay_publishes_regime_after_confirmation_and_keeps_alerts_waiting(tmp_path):
    store = Store(tmp_path / "tie.db")
    minutes = [
        Bar(candle.time + index * MINUTE, candle.open, candle.high, candle.low, candle.close)
        for candle in make_candles(RISING)
        for index in range(15)
    ]
    store.save_minutes(minutes)
    cutoff = OPENING + len(RISING) * PERIOD
    replay = Replay(store, DAY, cutoff)
    assert replay.frame(cutoff - MINUTE).snapshot().regime == "Uncertain"
    snapshot = replay.frame(cutoff).snapshot()
    assert snapshot.regime == "Bullish"
    assert (snapshot.direction, snapshot.signal, snapshot.candidates) == ("WAIT", None, [])

    stale = Store(tmp_path / "stale.db")
    stale.save_minutes(minutes[1:])
    assert Replay(stale, DAY, cutoff).frame(cutoff).snapshot().regime == "Uncertain"
