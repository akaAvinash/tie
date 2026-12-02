# Shared project memory

TIE covers NIFTY 50 only with 15m primary and 5m confirmation, observing 09:15–09:45 IST. The planned signals are BUY CE, BUY PE and WAIT, with configurable OTM preference and manual validation. The UI uses the approved muted charcoal reference. Opus is optional and starts in shadow mode when enabled. Order placement is out of scope.

## Handoff log

### 2026-12-02 IST · Bootstrap

- Private repository [akaAvinash/tie](https://github.com/akaAvinash/tie) exists. `main` contains the GitHub seed README. The bootstrap branch is `bootstrap/local` in `E:\tie_intelligence\tie-kit`.
- FastAPI serves the built placeholder and `/health`. The placeholder reports process health only. No market-data endpoints or strategy features exist yet. Zerodha credentials remain in the parent workspace outside the Git repository and were not used.
- Laptop verification passed. `npm --prefix frontend run lint` and `npm --prefix frontend run build` succeeded. `npm --prefix frontend run test:coverage` passed 4 tests with 100% coverage for `src/health.js`. `python -m pytest backend/tests --cov=backend.app --cov-branch --cov-report=term-missing -W error` passed 3 tests with 100% statement coverage for `backend/app.py`, which has no branches. `npm --prefix frontend run test:smoke` passed 4 desktop and mobile scenarios in Chrome. GitHub CI runs separately on the PR.
- Gitleaks 8.30.1 cleared the base history and staged file snapshot before the bootstrap commit.
- Local runtime is `http://127.0.0.1:8787` when started using `README.md`. The production target is `https://tie.ksklabs.com`. The operator deferred server inspection, DNS, ingress, HTTPS, authentication, deployment and production health verification until the laptop build is ready. There is no deployed SHA or rollback target yet.
- The operator reported CodeRabbit as installed. The configuration matches the published V2 schema. Confirm its actual PR review and check name on GitHub. Both classic branch protection and a repository ruleset returned HTTP 403 because GitHub Pro is required for this private repository. Keep `main` unmerged until branch protection, required checks, independent approval and latest-commit review are verified.
- TIE Frontend and TIE Backend chats were created and are waiting for their handoffs. No feature work or feature worktrees have started.

Each follow-up entry records milestone, branch, PR URL, tested SHA, commands and outcomes, review state, deployment health if applicable, and remaining blockers. Keep credentials out of this file.
