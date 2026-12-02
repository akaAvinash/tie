import pytest


@pytest.fixture(autouse=True)
def isolate_backend_state(monkeypatch, tmp_path):
    monkeypatch.setenv("TIE_DB_PATH", str(tmp_path / "tie.db"))
    monkeypatch.delenv("TIE_LIVE", raising=False)
    monkeypatch.delenv("TIE_REPLAY_DATE", raising=False)
    monkeypatch.delenv("TIE_REPLAY_TIME", raising=False)
    monkeypatch.delenv("TIE_LOCAL_USERNAME", raising=False)
    monkeypatch.delenv("TIE_LOCAL_PASSWORD", raising=False)
