import sqlite3
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
import yaml
from anyio import to_thread
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS30Validator

from backend.app import app
from backend.market import IST, MINUTE, Bar, session_bounds
from backend.models import Contract, Signal
from backend.replay import database_path
from backend.store import Store

DAY = date(2026, 12, 2)
OPENING, _ = session_bounds(DAY)
AUTH = ("operator", "fixture-password")
SIGNALS = "/api/v1/signals"
SNAPSHOT = "/api/v1/snapshot"
UNKNOWN_FEEDBACK = f"{SIGNALS}/unknown/feedback"


@pytest.fixture(scope="module")
def contract():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    )


@pytest.fixture
def local_auth(monkeypatch):
    monkeypatch.setenv("TIE_LOCAL_PASSWORD", AUTH[1])
    return AUTH


def auth_headers(auth):
    if auth is None:
        return {}
    encoded = b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    return {"Authorization": f"Basic {encoded}"}


def validate(contract, path, method, status, payload):
    schema = contract["paths"][path][method]["responses"][status]["content"]["application/json"]["schema"]
    OAS30Validator(contract, format_checker=OAS30Validator.FORMAT_CHECKER).evolve(schema=schema).validate(payload)


def test_demo_and_replay_snapshots_match_contract(monkeypatch, contract):
    with TestClient(app) as client:
        response = client.get(SNAPSHOT)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    demo = response.json()
    validate(contract, SNAPSHOT, "get", "200", demo)
    assert (demo["mode"], demo["stale"], demo["direction"], demo["candles"]) == ("demo", True, "WAIT", [])
    assert datetime.fromisoformat(demo["as_of"]).utcoffset() == timedelta(0)

    Store(database_path()).save_minutes([
        Bar(OPENING + i * MINUTE, 100 + i, 103 + i, 99 + i, 102 + i)
        for i in range(30)
    ])
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    monkeypatch.setenv("TIE_REPLAY_TIME", "09:30")
    monkeypatch.setenv("TIE_LOCAL_PASSWORD", AUTH[1])
    with TestClient(app, headers=auth_headers(AUTH)) as client:
        response = client.get(SNAPSHOT)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    replay = response.json()
    validate(contract, SNAPSHOT, "get", "200", replay)
    assert (replay["mode"], replay["as_of"], replay["stale"]) == ("replay", "2026-12-02T04:00:00Z", False)
    assert replay["candles"] == [{
        "time": "2026-12-02T03:45:00Z",
        "open": 100.0, "high": 117.0, "low": 99.0, "close": 116.0, "closed": True,
    }]
    assert (replay["candidates"], replay["signal"], replay["regime"]) == ([], None, "Uncertain")


def test_replay_defaults_to_close_and_requires_date_for_time(monkeypatch, local_auth):
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get(SNAPSHOT).json()["as_of"] == "2026-12-02T10:00:00Z"
    monkeypatch.delenv("TIE_REPLAY_DATE")
    monkeypatch.setenv("TIE_REPLAY_TIME", "09:45")
    with pytest.raises(ValueError, match="requires TIE_REPLAY_DATE"), TestClient(app):
        pass


def test_private_routes_fail_closed_without_a_configured_password(monkeypatch):
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    with TestClient(app, headers={"Authorization": "Basic invalid"}) as client:
        assert client.get("/").status_code == 200
        assert client.get("/health").json() == {"status": "ok"}
        for response in (
            client.get(SNAPSHOT),
            client.get(SIGNALS),
            client.post(UNKNOWN_FEEDBACK, headers={"Idempotency-Key": "test"}, json={"verdict": "correct"}),
        ):
            assert response.status_code == 503
            assert "www-authenticate" not in response.headers
            assert response.json() == {"detail": "Local API authentication is not configured"}


@pytest.mark.parametrize("auth", [None, ("not-operator", AUTH[1]), (AUTH[0], "incorrect")])
def test_configured_app_challenges_page_and_api_for_missing_or_invalid_credentials(local_auth, auth):
    with TestClient(app, headers=auth_headers(auth)) as client:
        assert client.get("/health").status_code == 200
        for response in (
            client.get("/"),
            client.get(SNAPSHOT),
            client.get(SIGNALS),
            client.post(UNKNOWN_FEEDBACK, headers={"Idempotency-Key": "test"}, json={"verdict": "correct"}),
        ):
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == 'Basic realm="TIE"'


def test_malformed_credentials_use_the_same_configured_challenge(local_auth):
    with TestClient(app, headers={"Authorization": "Basic invalid"}) as client:
        response = client.get(SIGNALS)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Basic realm="TIE"'
    assert response.headers["cache-control"] == "no-store"


def test_auth_accepts_the_configured_username(monkeypatch, local_auth):
    monkeypatch.setenv("TIE_LOCAL_USERNAME", "analyst")
    with TestClient(app, headers=auth_headers(("analyst", local_auth[1]))) as client:
        assert client.get("/").status_code == 200
        assert client.get(SNAPSHOT).json()["mode"] == "demo"
        assert client.get(SIGNALS).json() == []
        assert client.get(SIGNALS, headers=auth_headers(local_auth)).status_code == 401


def test_signal_feedback_is_validated_idempotent_and_audited_across_api_restarts(contract, local_auth):
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get(SIGNALS).json() == []
        unknown = client.post(UNKNOWN_FEEDBACK, headers={"Idempotency-Key": "test"}, json={"verdict": "correct"})
        assert unknown.status_code == 404

    store = Store(database_path())
    signal = Signal(
        id="fixture-1", created_at=OPENING.astimezone(IST), direction="BUY_CE", outcome="unavailable",
        reasons=["fixture"], judge_status="off",
        contract=Contract(symbol="FIXTURE", expiry=DAY, strike=25000, side="CE",
                          quote_time=OPENING.astimezone(IST), score=80),
    )
    store.save_signal(signal)
    with pytest.raises(sqlite3.IntegrityError):
        store.save_signal(signal.model_copy(update={"direction": "BUY_PE"}))

    feedback_path = f"{SIGNALS}/{signal.id}/feedback"
    first_key = {"Idempotency-Key": "initial / decision"}
    second_key = {"Idempotency-Key": "x" * 128}
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert "feedback" not in client.get(SIGNALS).json()[0]
        for invalid in (
            {}, {"verdict": "maybe"}, {"verdict": "correct", "note": None},
            {"verdict": "correct", "note": "x" * 1001}, {"verdict": "correct", "ntoe": "typo"},
        ):
            assert client.post(feedback_path, headers=first_key, json=invalid).status_code == 422
        for invalid_key in ({}, {"Idempotency-Key": ""}, {"Idempotency-Key": "x" * 129}):
            invalid = client.post(feedback_path, headers=invalid_key, json={"verdict": "correct"})
            assert invalid.status_code == 422
        first = client.post(feedback_path, headers=first_key, json={"verdict": "correct"})
        second = client.post(
            feedback_path, headers=second_key, json={"verdict": "inconclusive", "note": "x" * 1000},
        )

    assert first.status_code == second.status_code == 200
    original = first.json()
    operation_path = f"{SIGNALS}/{{id}}/feedback"
    validate(contract, operation_path, "post", "200", original)
    validate(contract, operation_path, "post", "200", second.json())
    assert first.headers["cache-control"] == "no-store"
    assert 0 < original["revision"] < second.json()["revision"]
    assert datetime.fromisoformat(original["saved_at"]).tzinfo == UTC
    assert original["note"] == ""

    with TestClient(app, headers=auth_headers(local_auth)) as client:
        replayed = client.post(feedback_path, headers=first_key, json={"verdict": "correct", "note": ""})
        conflict = client.post(feedback_path, headers=first_key, json={"verdict": "incorrect"})
        response = client.get(SIGNALS)
    assert replayed.status_code == 200
    assert replayed.json() == original
    assert conflict.status_code == 409
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    records = response.json()
    validate(contract, SIGNALS, "get", "200", records)
    assert records[0]["direction"] == "BUY_CE"
    assert records[0]["created_at"] == "2026-12-02T03:45:00Z"
    assert records[0]["contract"]["quote_time"] == records[0]["created_at"]
    assert records[0]["feedback"] == {"verdict": "inconclusive", "note": "x" * 1000}
    with closing(sqlite3.connect(database_path())) as db:
        assert db.execute("SELECT verdict, note FROM feedback ORDER BY revision").fetchall() == [
            ("correct", ""), ("inconclusive", "x" * 1000),
        ]
        assert db.execute("SELECT actor, idempotency_key FROM feedback_requests ORDER BY revision").fetchall() == [
            ("operator", first_key["Idempotency-Key"]), ("operator", second_key["Idempotency-Key"]),
        ]
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_storage_failure_leaves_page_health_and_demo_available(monkeypatch, tmp_path, local_auth):
    database = tmp_path / "missing" / "tie.db"
    monkeypatch.setenv("TIE_DB_PATH", str(database))
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get(SNAPSHOT).json()["mode"] == "demo"
        history = client.get(SIGNALS)
        assert history.status_code == 503
        assert history.json() == {"detail": "Local storage unavailable"}
        first_attempt = client.post(
            UNKNOWN_FEEDBACK, headers={"Idempotency-Key": "test"}, json={"verdict": "correct"},
        )
        assert first_attempt.status_code == 503

        database.parent.mkdir()
        assert client.get(SIGNALS).json() == []
        retry = client.post(UNKNOWN_FEEDBACK, headers={"Idempotency-Key": "test"}, json={"verdict": "correct"})
        assert retry.status_code == 404


def test_replay_reports_unavailable_storage_and_keeps_health_accessible(monkeypatch, tmp_path, local_auth):
    monkeypatch.setenv("TIE_DB_PATH", str(tmp_path / "missing" / "tie.db"))
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get(SNAPSHOT).status_code == 503
        assert client.get("/health").json() == {"status": "ok"}


def test_slow_storage_does_not_borrow_workers_needed_by_page_or_liveness(monkeypatch, local_auth):
    initializing = Event()
    release = Event()

    class SlowStore(Store):
        def __init__(self, path):
            initializing.set()
            assert release.wait(timeout=10)
            super().__init__(path)

    monkeypatch.setattr("backend.app.Store", SlowStore)

    def limit_shared_workers():
        to_thread.current_default_thread_limiter().total_tokens = 1

    def check_liveness(client):
        assert client.get("/").status_code == 200
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get(SNAPSHOT).json()["mode"] == "demo"

    with TestClient(app, headers=auth_headers(local_auth)) as client:
        client.portal.call(limit_shared_workers)
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(client.get, SIGNALS)
            try:
                assert initializing.wait(timeout=5)
                second = pool.submit(client.get, SIGNALS)
                pool.submit(check_liveness, client).result(timeout=5)
            finally:
                release.set()
            assert first.result(timeout=5).json() == []
            assert second.result(timeout=5).json() == []


def test_writer_waiting_for_sqlite_does_not_delay_signal_history(monkeypatch, local_auth):
    store = Store(database_path())
    store.save_signal(Signal(id="queued-write", created_at=OPENING, direction="WAIT", outcome="pending", reasons=[]))
    writing = Event()
    save_feedback = Store.save_feedback

    def signal_write_started(*args, **kwargs):
        writing.set()
        return save_feedback(*args, **kwargs)

    monkeypatch.setattr(Store, "save_feedback", signal_write_started)
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get(SIGNALS).status_code == 200
        with closing(sqlite3.connect(database_path())) as writer, ThreadPoolExecutor(max_workers=2) as pool:
            writer.execute("BEGIN IMMEDIATE")
            feedback = pool.submit(
                client.post,
                f"{SIGNALS}/queued-write/feedback",
                headers={"Idempotency-Key": "queued"},
                json={"verdict": "correct"},
            )
            try:
                assert writing.wait(timeout=3)
                history = pool.submit(client.get, SIGNALS).result(timeout=3)
                assert history.status_code == 200
                assert history.json()[0]["id"] == "queued-write"
            finally:
                writer.rollback()
            assert feedback.result(timeout=3).status_code == 200


def test_missing_initialized_database_returns_unavailable_without_recreating_it(local_auth):
    path = database_path()
    store = Store(path)
    store.save_signal(Signal(id="kept", created_at=OPENING, direction="WAIT", outcome="pending", reasons=[]))
    with TestClient(app, headers=auth_headers(local_auth)) as client:
        assert client.get(SIGNALS).json()[0]["id"] == "kept"
        backup = path.with_name("moved.db")
        path.rename(backup)
        missing = client.get(SIGNALS)
        assert missing.status_code == 503
        assert not path.exists()
        backup.rename(path)
        assert client.get(SIGNALS).json()[0]["id"] == "kept"
