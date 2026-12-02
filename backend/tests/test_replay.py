import sys
from datetime import UTC, date, time, timedelta
from types import SimpleNamespace

import pytest

from backend import replay as replay_module
from backend.market import MINUTE, Bar, session_bounds
from backend.models import Snapshot
from backend.replay import OPTIONS_UNAVAILABLE, Replay, _december_2_fixture, main, replay_cutoff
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


def test_off_grid_row_cannot_fill_missing_minute(store):
    minutes = candles(OPENING, 15)
    off_grid_row = candles(OPENING + timedelta(minutes=2, seconds=30), 1, base=999)
    store.save_minutes(minutes[:2] + off_grid_row + minutes[3:])
    cutoff = OPENING + 15 * MINUTE
    replay = Replay(store, DAY, cutoff)
    frame = replay.frame(cutoff)
    assert frame.stale
    assert not frame.fifteen_minute
    assert len(frame.five_minute) == 2
    assert "14/30 spot minutes (1 missing before cutoff, 15 beyond cutoff)" in replay.coverage()[0]


def test_december_2_full_session_is_as_of_invariant(store, tmp_path):
    fixture = _december_2_fixture()
    store.save_minutes(fixture)
    prefix_store = Store(tmp_path / "december-2-prefix.db")
    prefix_store.save_minutes([bar for bar in fixture if bar.time < OPENING])
    session = [bar for bar in fixture if bar.time >= OPENING]
    frames = list(Replay(store, DAY, CLOSING).frames())
    assert len(frames) == len(session) == 375

    for frame, minute in zip(frames, session, strict=True):
        prefix_store.save_minutes([minute])
        prefix = Replay(prefix_store, DAY, frame.as_of).frame(frame.as_of)
        assert frame.as_of == minute.time + MINUTE
        assert frame == prefix
        assert frame.snapshot() == prefix.snapshot()
        assert not frame.stale

    assert frames[29].as_of == replay_cutoff(DAY, time(9, 45))
    assert frames[-1].as_of == CLOSING
    assert sum(candle.time >= OPENING for candle in frames[-1].five_minute) == 75
    assert sum(candle.time >= OPENING for candle in frames[-1].fifteen_minute) == 25
    assert frames[-1].snapshot().regime == "Bullish"


def test_replay_passes_closed_candles_and_feed_health_to_live_evaluator(store, monkeypatch):
    store.save_minutes(candles(OPENING, 45))
    replay = Replay(store, DAY, OPENING + 46 * MINUTE)
    cutoff = OPENING + 31 * MINUTE
    calls = []

    def evaluate(primary, confirmation, *, as_of, feed_stale):
        calls.append((primary, confirmation, as_of, feed_stale))
        if feed_stale:
            return SimpleNamespace(confirmed_at=None, regime="Uncertain", evidence_score=None)
        return SimpleNamespace(confirmed_at=as_of, regime="Bullish", evidence_score=83, option_side="CE")

    monkeypatch.setattr(replay_module, "evaluate_signal", evaluate)
    snapshot = replay.frame(cutoff).snapshot()
    assert snapshot.regime == "Bullish"
    assert snapshot.evidence_score == 83
    assert (snapshot.direction, snapshot.candidates, snapshot.signal) == ("WAIT", [], None)
    primary, confirmation, as_of, stale = calls[0]
    assert (as_of, stale) == (cutoff, False)
    assert [candle.time for candle in primary] == [OPENING, OPENING + 15 * MINUTE]
    assert [candle.time for candle in confirmation] == [OPENING + i * 5 * MINUTE for i in range(6)]
    assert all(candle.closed for candle in primary + confirmation)

    stale_snapshot = replay.frame(replay.cutoff).snapshot()
    assert calls[-1][2:] == (replay.cutoff, True)
    assert stale_snapshot.regime == "Uncertain"
    assert stale_snapshot.evidence_score is None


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
    assert "local NIFTY 50 spot cache" in result.err
    assert "Opening window 09:15 to 09:45 IST: 0/30 spot minutes (2 missing before cutoff, 28 beyond cutoff)" in result.err


@pytest.mark.parametrize(
    ("cutoff_args", "count", "last_as_of"),
    [(["--until", "09:45"], 30, OPENING + 30 * MINUTE), ([], 375, CLOSING)],
)
def test_synthetic_cli_labels_data_and_reports_coverage(monkeypatch, capsys, tmp_path, cutoff_args, count, last_as_of):
    cache = tmp_path / "operator.db"
    cache.write_bytes(b"operator database sentinel")
    monkeypatch.setenv("TIE_DB_PATH", str(cache))
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-02", "--synthetic", *cutoff_args])
    main()
    assert cache.read_bytes() == b"operator database sentinel"
    result = capsys.readouterr()
    frames = [Snapshot.model_validate_json(line) for line in result.out.splitlines()]
    assert len(frames) == count
    assert all(not frame.stale and frame.direction == "WAIT" and not frame.candidates for frame in frames)
    assert all(frame.signal is None for frame in frames)
    assert frames[-1].as_of == last_as_of
    assert "synthetic December 2 NIFTY 50 spot fixture" in result.err
    assert "Replay evaluation:" in result.err
    assert "Opening window 09:15 to 09:45 IST: 30/30 spot minutes (0 missing before cutoff, 0 beyond cutoff)" in result.err
    assert f"Full session 09:15 to 15:30 IST: {count}/375 spot minutes (0 missing before cutoff, {375 - count} beyond cutoff)" in result.err
    assert OPTIONS_UNAVAILABLE in result.err


def test_synthetic_cli_rejects_other_dates(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-01", "--synthetic"])
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2
    assert "available for 2026-12-02" in capsys.readouterr().err


def test_replay_cli_rejects_outside_session(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-02", "--until", "08:30"])
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2
    assert "Replay time must be within" in capsys.readouterr().err
