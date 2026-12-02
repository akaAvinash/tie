import sys
from datetime import UTC, date, time, timedelta

import pytest

from backend.market import MINUTE, Bar, session_bounds
from backend.models import Snapshot
from backend.replay import OPTIONS_UNAVAILABLE, Replay, main, replay_cutoff
from backend.store import Store

DAY = date(2026, 12, 2)
OPENING, CLOSING = session_bounds(DAY)
YESTERDAY = date(2026, 12, 1)


def candles(opening, count, base=100):
    return [
        Bar(opening + i * MINUTE, base + i, base + i + 4, base + i - 1, base + i + 1)
        for i in range(count)
    ]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "replay.db")


def test_december_2_fixture_replays_at_each_closed_minute_with_prefix_invariance(store, tmp_path):
    _, prior_close = session_bounds(YESTERDAY)
    previous = candles(prior_close - 15 * MINUTE, 15, base=50)
    minutes = candles(OPENING, 30)
    store.save_minutes(previous + minutes + candles(OPENING + 30 * MINUTE, 30, base=999))
    cutoff = replay_cutoff(DAY, time(9, 45))
    replay = Replay(store, DAY, cutoff)
    assert OPENING.isoformat() == "2026-12-02T03:45:00+00:00"
    assert cutoff.isoformat() == "2026-12-02T04:15:00+00:00"
    assert replay_cutoff(DAY, None) == CLOSING
    first = replay.frame(OPENING)
    assert first.stale
    assert len(first.fifteen_minute) == 1

    frames = list(replay.frames())
    assert len(frames) == 30
    prefix_store = Store(tmp_path / "prefix.db")
    prefix_store.save_minutes(previous)
    for index, frame in enumerate(frames):
        prefix_store.save_minutes([minutes[index]])
        assert not frame.stale
        assert frame.as_of == OPENING + (index + 1) * MINUTE
        assert frame == Replay(prefix_store, DAY, frame.as_of).frame(frame.as_of)
    assert frames[3].five_minute[-1].time < prior_close
    assert frames[4].five_minute[-1].time == OPENING
    assert frames[13].fifteen_minute[-1].time < prior_close
    assert frames[14].fifteen_minute[-1].time == OPENING
    assert frames[-1].fifteen_minute[-1].model_dump() == {
        "time": OPENING + 15 * MINUTE,
        "open": 115.0,
        "high": 133.0,
        "low": 114.0,
        "close": 130.0,
        "closed": True,
    }
    assert frames[-1].snapshot().direction == "WAIT"
    assert frames[-1].snapshot().candidates == []
    assert frames[-1].snapshot().signal is None


def test_gap_drops_affected_aggregates_and_outside_session_rows_are_excluded(store):
    initial = candles(OPENING, 20)
    store.save_minutes(initial[:2] + initial[3:])
    store.save_minutes(candles(OPENING - MINUTE, 1) + candles(CLOSING, 15))
    cutoff = OPENING + 20 * MINUTE
    frame = Replay(store, DAY, cutoff).frame(cutoff)
    assert frame.stale
    assert not frame.fifteen_minute
    assert [candle.time for candle in frame.five_minute] == [
        OPENING + 5 * MINUTE, OPENING + 10 * MINUTE, OPENING + 15 * MINUTE,
    ]


@pytest.mark.parametrize("local_time", [time(9, 14), time(15, 31), time(9, 30, tzinfo=UTC)])
def test_invalid_replay_time(local_time):
    with pytest.raises(ValueError, match="within"):
        replay_cutoff(DAY, local_time)


def test_replay_cannot_step_past_loaded_cutoff(store):
    with pytest.raises(ValueError, match="selected session"):
        Replay(store, DAY, CLOSING + MINUTE)
    replay = Replay(store, DAY, OPENING)
    with pytest.raises(ValueError, match="outside the loaded window"):
        replay.frame(OPENING + MINUTE)


def test_replay_cli_returns_snapshot_lines_and_records_missing_options(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-02", "--until", "09:17"])
    main()
    result = capsys.readouterr()
    frames = [Snapshot.model_validate_json(line) for line in result.out.splitlines()]
    assert len(frames) == 2
    assert all(frame.mode == "replay" and frame.stale for frame in frames)
    assert frames[-1].as_of == OPENING + 2 * MINUTE
    assert OPTIONS_UNAVAILABLE in result.err


def test_replay_cli_rejects_outside_session(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-02", "--until", "08:30"])
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2
    assert "Replay time must be within" in capsys.readouterr().err
