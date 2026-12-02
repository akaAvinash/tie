# Paste into Codex backend thread

Read `AGENTS.md`, `README.md`, `MEMORY.md` and the shared docs. Begin when the merged local bootstrap is verified, the operator releases the handoff and your dedicated worktree is ready. Own `backend/` and its tests.

1. Implement the read-only Zerodha adapter, instrument discovery, historical candles, replay, SQLite and API contract endpoints with fixtures.
2. Implement the deterministic technical engine and option ranking, outcomes and feedback, live feed and stale-data gates.
3. Add the optional Opus shadow judge and integration QA.

Implement `docs/architecture.md` and the API contract. Verify broker capabilities and rate limits against official documentation. Keep secrets outside Git and exclude order placement. Test prefix invariance and the December 2, 2026 replay. Record unavailable historical options data. Verify readiness before any live session and record which hours the live test covers. Keep Opus off or in shadow mode until measured, and enforce it only with explicit operator approval.

Each milestone PR must pass CodeRabbit and CI. Coordinate frontend milestones and wait for merge and smoke testing in the authorized environment before advancing. Record actual tests, SHA, health and blockers.
