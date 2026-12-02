# TIE — Technical Intelligence Engine
Standalone NIFTY 50 research and alert-only prototype. The production target is `https://tie.ksklabs.com`. The current application is a local bootstrap page with a process health endpoint. Start with `prompts/00-bootstrap.md`, then use `prompts/01-frontend.md` and `prompts/02-backend.md` for the feature handoffs. Both feature chats must read `AGENTS.md`, `MEMORY.md`, the docs and the API contract. TIE has no order placement or automatic execution.

## Sequence
1. Bootstrap the private GitHub repository, laptop application, CI, CodeRabbit and branch protection. Merge only after the PR satisfies the review gates.
2. Freeze the API contract and release the frontend and backend handoffs in dedicated worktrees once the operator confirms the feature start criteria. Integrate and verify each milestone locally after the required reviews and tests.
3. Once the integrated laptop build is ready and the operator authorizes server work, inspect existing ingress, prepare authentication and TLS, and deploy and verify the merged release. Verify data and access before any live session.
4. Record replay results, outcomes and manual feedback. Compare deterministic signals with the optional Opus judge in shadow mode.

The starter prompts describe the original server-first sequence. The operator's current instruction defers server inspection, DNS, ingress, TLS and deployment until the application is ready on the laptop. `MEMORY.md` records the current gates and blockers.

## Run the bootstrap locally on Windows

Run these commands from the repository root with Python 3.12 and Node.js 24 installed.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-test.txt
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8787
```

Open [the TIE bootstrap page](http://127.0.0.1:8787). [`/health`](http://127.0.0.1:8787/health) reports process health. The bootstrap uses no broker credentials. Keep credentials outside the repository.

Run the local checks after building the frontend. The Playwright suite starts its own loopback server and needs the virtual environment's Python on `PATH`.

```powershell
$env:PATH = "$(Resolve-Path .venv\Scripts);$env:PATH"
npm --prefix frontend run lint
npm --prefix frontend run test:coverage
python -m pytest backend/tests --cov=backend.app --cov-branch --cov-report=term-missing
npx --prefix frontend playwright install chromium
npm --prefix frontend run test:smoke
```
