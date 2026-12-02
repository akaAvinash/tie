# Backend market data and replay

Run these commands from the worktree root after following the laptop build instructions in the main README. The backend uses `tie.db` in the current directory by default. Set `TIE_DB_PATH` to choose another local database. Use one ingestion process per Kite API key.

## Cache a session

Set `KITE_API_KEY` and `KITE_ACCESS_TOKEN` in the ingestion process environment from the operator's external credential source. The command requires an active Kite session with historical market data access.

```powershell
python -m backend.ingest 2026-12-02
```

The command reads the Kite instrument master once per IST day when cached and downloads completed NIFTY 50 spot minutes for the requested session and the previous seven calendar days. `--warmup-days 0` loads only the selected date. Dates without data produce zero rows. Retrying updates the cached OHLC values by opening timestamp. [Kite instrument master](https://kite.trade/docs/connect/v3/market-data-and-instruments/) · [Kite historical candles](https://kite.trade/docs/connect/v3/historical/) · [Kite rate limits](https://kite.trade/docs/connect/v3/exceptions/#api-rate-limit)

## Replay and API

```powershell
python -m backend.replay 2026-12-02 --until 09:45
$env:TIE_REPLAY_DATE = '2026-12-02'
$env:TIE_REPLAY_TIME = '09:45'
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8787
```

The CLI prints one snapshot per completed minute and accepts an optional IST cutoff. When `TIE_REPLAY_DATE` is set, `/api/v1/snapshot` returns the snapshot at `TIE_REPLAY_TIME`, which defaults to 15:30 IST. Without a selected date, the API starts in empty demo mode. Complete 15-minute candles appear in the snapshot and complete five-minute candles are available to the backend replay engine. A missing current-session minute marks the snapshot stale. Times in the response are UTC.

Replay has no historical option quotes or depth. Kite's continuous history covers daily candles for expired futures. The replay returns `WAIT`, an empty candidates list, and no signal. Signal history and feedback endpoints support stored signals, with each feedback revision recorded in SQLite. [Kite continuous history](https://kite.trade/docs/connect/v3/historical/#continuous-data) · [Zerodha developer forum on expired options](https://kite.trade/forum/discussion/15733/historical-options-data)
