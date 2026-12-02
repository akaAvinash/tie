import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS30Validator

from backend.app import app
from backend.market import IST, MINUTE, Bar, session_bounds
from backend.models import Contract, Signal
from backend.replay import database_path
from backend.store import Store

DAY = date(2026, 12, 2)
OPENING, _ = session_bounds(DAY)


@pytest.fixture(scope="module")
def contract():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    )


def validate(contract, path, method, status, payload):
    schema = contract["paths"][path][method]["responses"][status]["content"]["application/json"]["schema"]
    OAS30Validator(contract, format_checker=OAS30Validator.FORMAT_CHECKER).evolve(schema=schema).validate(payload)


def test_demo_and_replay_snapshots_match_contract(monkeypatch, contract):
    path = "/api/v1/snapshot"
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 200
    demo = response.json()
    validate(contract, path, "get", "200", demo)
    assert (demo["mode"], demo["stale"], demo["direction"], demo["candles"]) == ("demo", True, "WAIT", [])
    assert datetime.fromisoformat(demo["as_of"]).utcoffset() == timedelta(0)

    Store(database_path()).save_minutes([
        Bar(OPENING + i * MINUTE, 100 + i, 103 + i, 99 + i, 102 + i)
        for i in range(30)
    ])
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    monkeypatch.setenv("TIE_REPLAY_TIME", "09:30")
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 200
    replay = response.json()
    validate(contract, path, "get", "200", replay)
    assert (replay["mode"], replay["as_of"], replay["stale"]) == ("replay", "2026-12-02T04:00:00Z", False)
    assert replay["candles"] == [{
        "time": "2026-12-02T03:45:00Z",
        "open": 100.0, "high": 117.0, "low": 99.0, "close": 116.0, "closed": True,
    }]
    assert (replay["candidates"], replay["signal"]) == ([], None)


def test_replay_defaults_to_close_and_requires_date_for_time(monkeypatch):
    monkeypatch.setenv("TIE_REPLAY_DATE", "2026-12-02")
    with TestClient(app) as client:
        assert client.get("/api/v1/snapshot").json()["as_of"] == "2026-12-02T10:00:00Z"
    monkeypatch.delenv("TIE_REPLAY_DATE")
    monkeypatch.setenv("TIE_REPLAY_TIME", "09:45")
    with pytest.raises(ValueError, match="requires TIE_REPLAY_DATE"), TestClient(app):
        pass


def test_signal_feedback_is_validated_and_audited_across_api_restarts(contract):
    path = "/api/v1/signals"
    with TestClient(app) as client:
        assert client.get(path).json() == []
        assert client.post(f"{path}/unknown/feedback", json={"verdict": "correct"}).status_code == 404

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
    feedback_path = f"{path}/{signal.id}/feedback"
    with TestClient(app) as client:
        assert "feedback" not in client.get(path).json()[0]
        for invalid in ({}, {"verdict": "maybe"}, {"verdict": "correct", "note": None},
                        {"verdict": "correct", "note": "x" * 1001}):
            assert client.post(feedback_path, json=invalid).status_code == 422
        first = client.post(feedback_path, json={"verdict": "correct"})
        second = client.post(feedback_path, json={"verdict": "inconclusive", "note": "x" * 1000})
    assert first.status_code == second.status_code == 200
    assert datetime.fromisoformat(first.json()["saved_at"]).tzinfo == UTC
    assert first.json()["note"] == ""

    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 200
    records = response.json()
    validate(contract, path, "get", "200", records)
    assert records[0]["direction"] == "BUY_CE"
    assert records[0]["created_at"] == "2026-12-02T03:45:00Z"
    assert records[0]["contract"]["quote_time"] == records[0]["created_at"]
    assert records[0]["feedback"] == {"verdict": "inconclusive", "note": "x" * 1000}
    with sqlite3.connect(database_path()) as db:
        assert db.execute("SELECT verdict, note FROM feedback ORDER BY revision").fetchall() == [
            ("correct", ""), ("inconclusive", "x" * 1000),
        ]
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
