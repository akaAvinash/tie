import runpy
import sys

import pytest


def test_ingest_module_entry_point_requires_credentials(monkeypatch):
    monkeypatch.delitem(sys.modules, "backend.ingest", raising=False)
    monkeypatch.setattr(sys, "argv", ["ingest", "2026-12-02"])
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_ACCESS_TOKEN", raising=False)
    with pytest.raises(SystemExit) as raised:
        runpy.run_module("backend.ingest", run_name="__main__")
    assert raised.value.code == 2


def test_replay_module_entry_point(monkeypatch, capsys):
    monkeypatch.delitem(sys.modules, "backend.replay", raising=False)
    monkeypatch.setattr(sys, "argv", ["replay", "2026-12-02", "--until", "09:16"])
    runpy.run_module("backend.replay", run_name="__main__")
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 1
    assert "Historical option quotes and depth are unavailable" in output.err
