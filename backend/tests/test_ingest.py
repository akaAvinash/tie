import sys
from datetime import date
from unittest.mock import Mock, call

import pytest

from backend.ingest import ingest, main
from backend.kite import KiteError
from backend.market import MINUTE, NIFTY_SPOT, Bar, Instrument, session_bounds
from backend.store import Store

DAY = date(2026, 12, 2)
OPENING, CLOSING = session_bounds(DAY)
YESTERDAY = date(2026, 12, 1)
SPOT = Instrument(NIFTY_SPOT, 101, 0, None, None, None)
OPTION = Instrument("NFO:NIFTY26DEC25000CE", 102, 65, date(2026, 12, 29), 25000, "CE")


def test_ingest_uses_cached_master_and_only_closed_minutes_from_today(tmp_path):
    store = Store(tmp_path / "tie.db")
    broker = Mock()
    broker.instruments.return_value = [SPOT, OPTION]
    yesterday_open, yesterday_close = session_bounds(YESTERDAY)
    initial = Bar(OPENING, 100.0, 103.0, 99.0, 101.0)
    corrected = Bar(OPENING, 100.0, 104.0, 99.0, 102.0)
    broker.minute_candles.side_effect = [[], [initial], [corrected]]
    now = (OPENING + MINUTE).replace(second=29)
    assert ingest(broker, store, DAY, now, 1) == {YESTERDAY: 0, DAY: 1}
    assert ingest(broker, store, DAY, now, 0) == {DAY: 1}
    broker.instruments.assert_called_once()
    assert broker.minute_candles.call_args_list == [
        call(SPOT, yesterday_open, yesterday_close),
        call(SPOT, OPENING, OPENING + MINUTE),
        call(SPOT, OPENING, OPENING + MINUTE),
    ]
    reopened = Store(store.path)
    assert reopened.instruments(DAY) == [OPTION, SPOT]
    assert reopened.minutes(OPENING, OPENING + MINUTE) == [corrected]


def test_ingest_refreshes_master_by_current_ist_date_and_skips_unclosed_session(tmp_path):
    store = Store(tmp_path / "tie.db")
    store.save_instruments(YESTERDAY, [SPOT])
    broker = Mock()
    broker.instruments.return_value = [SPOT, OPTION]
    assert ingest(broker, store, DAY, OPENING, 0) == {DAY: 0}
    broker.instruments.assert_called_once()
    broker.minute_candles.assert_not_called()
    assert store.instruments(YESTERDAY) == [SPOT]
    assert store.instruments(DAY) == [OPTION, SPOT]


@pytest.mark.parametrize(("day", "warmup", "message"), [
    (DAY, -1, "Warmup"), (DAY, 8, "Warmup"), (DAY, 0, "future"),
])
def test_invalid_ingest_requests_leave_cache_and_broker_untouched(tmp_path, day, warmup, message):
    store = Store(tmp_path / "tie.db")
    broker = Mock()
    with pytest.raises(ValueError, match=message):
        ingest(broker, store, day, CLOSING - 24 * 60 * MINUTE, warmup)
    assert broker.mock_calls == []
    assert store.instruments(DAY) == []


def test_ingest_cli_reports_only_counts_and_sanitizes_broker_failures(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ingest", "2026-12-02", "--warmup-days", "0"])
    monkeypatch.setenv("KITE_API_KEY", "fixture-key")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "fixture-token")
    fake_ingest = Mock(side_effect=[{DAY: 375}, KiteError("Kite rate limit reached.")])
    monkeypatch.setattr("backend.ingest.ingest", fake_ingest)
    main()
    assert capsys.readouterr().out == "2026-12-02 · 375 completed spot minutes\n"
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 1
    assert capsys.readouterr().err == "Kite rate limit reached.\n"


def test_ingest_cli_requires_credentials(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ingest", "2026-12-02"])
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_ACCESS_TOKEN", raising=False)
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2
    assert "for this process" in capsys.readouterr().err
