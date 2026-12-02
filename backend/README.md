# Backend market data and replay

Run these commands from the worktree root after following the laptop build instructions in the main README. The backend uses `tie.db` in the current directory by default. Set `TIE_DB_PATH` to choose another local database. Use one ingestion process per Kite API key.

## Cache a session

Set `KITE_API_KEY` and `KITE_ACCESS_TOKEN` in the ingestion process environment from the operator's external credential source. The command requires an active Kite session with historical market data access.

```powershell
python -m backend.ingest 2026-12-02
```

The command reads the Kite instrument master once per IST day when cached and downloads completed NIFTY 50 spot minutes for the requested session and the previous seven calendar days. `--warmup-days 0` loads only the selected date. Dates without data produce zero rows. Retrying updates the cached OHLC values by opening timestamp. [Kite instrument master](https://kite.trade/docs/connect/v3/market-data-and-instruments/) · [Kite historical candles](https://kite.trade/docs/connect/v3/historical/) · [Kite rate limits](https://kite.trade/docs/connect/v3/exceptions/#api-rate-limit)

## Live laptop dashboard

Load `KITE_API_KEY` and `KITE_ACCESS_TOKEN` into the local process environment from the operator's external credential file. Use an active Kite session with access to market data. In the same PowerShell session, start one dashboard worker on loopback.

```powershell
Remove-Item Env:TIE_REPLAY_DATE, Env:TIE_REPLAY_TIME -ErrorAction SilentlyContinue
$env:TIE_LIVE = '1'
$tiePassword = Read-Host 'Set a local TIE password' -AsSecureString
$env:TIE_LOCAL_PASSWORD = [System.Net.NetworkCredential]::new('', $tiePassword).Password
Remove-Variable tiePassword
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787/` and sign in with the local username and password. The API warms the 15-minute and five-minute charts from cached and historical spot bars, then reads spot and nearby NIFTY option books over Kite's market-data WebSocket during the regular session. Ranked contracts appear after a confirmed setup and valid fresh option depth. The current view shows `WAIT` outside the session and while spot data is stale, required candles are missing, or no option qualifies. Each new alert is saved before it appears. Start the process with an active token for the session you want to watch. [Kite WebSocket market data](https://kite.trade/docs/connect/v3/websocket/)

## Replay and API

```powershell
python -m backend.replay 2026-12-02 --until 09:45
Remove-Item Env:TIE_LIVE -ErrorAction SilentlyContinue
$env:TIE_REPLAY_DATE = '2026-12-02'
$env:TIE_REPLAY_TIME = '09:45'
$tiePassword = Read-Host 'Set a local TIE password' -AsSecureString
$env:TIE_LOCAL_PASSWORD = [System.Net.NetworkCredential]::new('', $tiePassword).Password
Remove-Variable tiePassword
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8787
```

The CLI prints one snapshot per completed minute and accepts an optional IST cutoff. When `TIE_REPLAY_DATE` is set, `/api/v1/snapshot` returns the snapshot at `TIE_REPLAY_TIME`, which defaults to 15:30 IST. When neither mode is selected, the API starts in empty demo mode. Complete 15-minute and five-minute candles appear in the snapshot. A missing current-session minute marks the snapshot stale. Times in the response are UTC.

Replay has no historical option quotes or depth. Kite's continuous history covers daily candles for expired futures. The replay returns `WAIT`, an empty candidates list, and no signal. Signal history and feedback endpoints support stored signals, with each feedback revision recorded in SQLite. [Kite continuous history](https://kite.trade/docs/connect/v3/historical/#continuous-data) · [Zerodha developer forum on expired options](https://kite.trade/forum/discussion/15733/historical-options-data)

Set an ASCII `TIE_LOCAL_PASSWORD` to unlock replay, signal history and feedback. The local user defaults to `operator`. Set `TIE_LOCAL_USERNAME` to choose a different ASCII name without colons. Browsers prompt for HTTP Basic credentials when opening the page at the loopback address. Liveness and the unconfigured empty demo remain available without credentials. [HTTP Basic authentication](https://www.rfc-editor.org/rfc/rfc7617.html)

Feedback requests require a client-generated `Idempotency-Key` of 1–128 characters. Reuse the key to retry the same verdict and note. A successful retry returns the original `revision` and `saved_at` even after a later revision. A new decision uses a new key. Each new feedback revision records the authenticated user in SQLite. Existing feedback revisions keep their original recorded data.

The page, process health and empty demo snapshot remain available if SQLite cannot open. Routes that need storage return HTTP 503 until the database is accessible.


## Market structure

Replay reports a market regime using closed 15-minute candles. A swing requires two adjacent candles on either side and becomes available when the second candle on its right closes. Two rising swing highs and lows indicate bullish structure. Two falling highs and lows indicate bearish structure. Mixed or equal pivots are range-bound, and stale data or insufficient pivots produce an uncertain regime. Replay continues to show WAIT while the remaining evidence and option checks are under development.

## Laptop rollback

The preceding backend version does not enforce local authentication or honor feedback idempotency keys.

1. Stop TIE. Keep the original shell settings and leave any browser tab with unconfirmed feedback open without reloading it. The retry key may exist only in that tab's memory.
2. To open the earlier UI, use a separate shell, browser tab and loopback port. In that shell, clear `TIE_REPLAY_DATE` and `TIE_REPLAY_TIME` and set `TIE_DB_PATH` to a separate, empty database.
3. Stop the earlier version and return to the original shell. Verify that `TIE_DB_PATH` points to the research database and that the replay and local authentication settings are correct. Restart the authenticated version on its original loopback port. In the original tab, use the dashboard's retry controls to recover signal history and retry the unconfirmed feedback with the same verdict and note. If the pending submission is missing, check the stored history before starting a new decision.
