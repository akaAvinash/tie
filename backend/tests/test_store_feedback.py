import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from threading import Barrier

import pytest

from backend.models import Feedback, Signal
from backend.store import Store

STAMP = datetime(2026, 12, 2, 4, 15, tzinfo=UTC)
SIGNAL = Signal(
    id="fixture", created_at=STAMP, direction="WAIT", outcome="unavailable", reasons=["fixture"],
)


def test_same_key_on_two_connections_returns_one_committed_revision(tmp_path):
    path = tmp_path / "tie.db"
    first_store, second_store = Store(path), Store(path)
    first_store.save_signal(SIGNAL)
    submit_at_once = Barrier(2, timeout=5)

    def send(store):
        submit_at_once.wait()
        return store.save_feedback(SIGNAL.id, Feedback(verdict="correct"), actor="operator", idempotency_key="one")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(send, (first_store, second_store))
    assert first == second
    assert first is not None
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT revision FROM feedback").fetchall() == [(first.revision,)]
        assert db.execute("SELECT actor, idempotency_key, revision FROM feedback_requests").fetchall() == [
            ("operator", "one", first.revision),
        ]


def test_same_key_is_scoped_to_each_principal_and_signal(tmp_path):
    store = Store(tmp_path / "tie.db")
    other_signal = SIGNAL.model_copy(update={"id": "other-fixture"})
    store.save_signal(SIGNAL)
    store.save_signal(other_signal)
    first = store.save_feedback(SIGNAL.id, Feedback(verdict="correct"), actor="analyst-1", idempotency_key="one")
    second = store.save_feedback(SIGNAL.id, Feedback(verdict="incorrect"), actor="analyst-2", idempotency_key="one")
    third = store.save_feedback(
        other_signal.id, Feedback(verdict="inconclusive"), actor="analyst-1", idempotency_key="one",
    )
    assert first.revision < second.revision < third.revision
    assert [signal.feedback.verdict for signal in store.signals()] == ["incorrect", "inconclusive"]


def test_open_store_upgrades_restored_database_and_preserves_legacy_feedback(tmp_path):
    path = tmp_path / "tie.db"
    store = Store(path)
    backup = tmp_path / "backup.db"
    with closing(sqlite3.connect(backup)) as old, old:
        old.executescript("""
            CREATE TABLE signals (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE feedback (
                revision INTEGER PRIMARY KEY, signal_id TEXT NOT NULL REFERENCES signals (id),
                saved_at TEXT NOT NULL, verdict TEXT NOT NULL, note TEXT NOT NULL
            );
        """)
        old.execute("INSERT INTO signals VALUES (?, ?, ?)", (SIGNAL.id, STAMP.isoformat(), SIGNAL.model_dump_json()))
        old.execute(
            "INSERT INTO feedback VALUES (?, ?, ?, ?, ?)",
            (7, SIGNAL.id, STAMP.isoformat(), "correct", "prior revision"),
        )

    backup.replace(path)
    with closing(sqlite3.connect(path)) as legacy:
        legacy.execute("BEGIN IMMEDIATE")
        try:
            assert store.signals()[0].feedback == Feedback(verdict="correct", note="prior revision")
            assert legacy.execute("PRAGMA user_version").fetchone() == (0,)
        finally:
            legacy.rollback()

    new = store.save_feedback(SIGNAL.id, Feedback(verdict="incorrect"), actor="operator", idempotency_key="one")
    assert new.revision > 7
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT revision FROM feedback ORDER BY revision").fetchall() == [(7,), (new.revision,)]
        assert db.execute("SELECT actor, revision FROM feedback_requests").fetchall() == [("operator", new.revision)]
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_open_store_follows_a_repointed_database_symlink(tmp_path):
    initial_path = tmp_path / "original.db"
    backup_path = tmp_path / "backup.db"
    Store(initial_path).save_signal(SIGNAL)
    backup_signal = SIGNAL.model_copy(update={"id": "restored"})
    Store(backup_path).save_signal(backup_signal)
    configured_path = tmp_path / "configured.db"
    try:
        configured_path.symlink_to(initial_path)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("The Windows test process lacks symlink creation permission")
        raise

    store = Store(configured_path)
    assert [signal.id for signal in store.signals()] == [SIGNAL.id]
    configured_path.unlink()
    configured_path.symlink_to(backup_path)
    assert [signal.id for signal in store.signals()] == [backup_signal.id]
