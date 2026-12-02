# Shared project memory

TIE covers NIFTY 50 only with 15m primary and 5m confirmation, observing 09:15–09:45 IST. The planned signals are BUY CE, BUY PE and WAIT, with configurable OTM preference and manual validation. The UI uses the approved muted charcoal reference. Opus is optional and starts in shadow mode when enabled. Order placement is out of scope.

## Handoff log

### 2026-12-02 IST · Bootstrap

- [akaAvinash/tie](https://github.com/akaAvinash/tie) was created privately and made public at the operator's request after GitHub rejected private branch protection on the current plan. `main` contains the GitHub seed README. The bootstrap branch is `bootstrap/local`.
- FastAPI serves the built placeholder and `/health`. The placeholder reports process health only. No market-data endpoints or strategy features exist yet. Zerodha credentials remain in the parent workspace outside the Git repository and were not used.
- Laptop verification passed. `npm --prefix frontend run lint` and `npm --prefix frontend run build` succeeded. `npm --prefix frontend run test:coverage` passed 4 tests with 100% coverage for `src/health.js`. `python -m pytest backend/tests --cov=backend.app --cov-branch --cov-report=term-missing -W error` passed 3 tests with 100% statement coverage for `backend/app.py`, which has no branches. `npm --prefix frontend run test:smoke` passed 4 desktop and mobile scenarios in Chrome. GitHub CI runs separately on the PR.
- Gitleaks 8.30.1 cleared the base history and staged file snapshot before the bootstrap commit.
- [Bootstrap PR #1](https://github.com/akaAvinash/tie/pull/1) was opened against `main`. [GitHub Actions run 46882732266](https://github.com/akaAvinash/tie/actions/runs/46882732266) passed `TIE build and tests` and `TIE secret scan` for `1f463dfa7ccbc44ae2d1d088913c8d0b0d304049`. The documented loopback URL returned 200 and `/health` returned `{"status":"ok"}`.
- Local runtime is `http://127.0.0.1:8787` when started using `README.md`. The production target is `https://tie.ksklabs.com`. The operator deferred server inspection, DNS, ingress, HTTPS, authentication, deployment and production health verification until the laptop build is ready. There is no deployed SHA or rollback target yet.
- The [required checks ruleset](https://github.com/akaAvinash/tie/rules/28565812) is active on `main` and binds `TIE build and tests`, `TIE secret scan` and `CodeRabbit` to their verified apps. It also requires a PR, an up-to-date branch and resolved conversations. The [approval ruleset](https://github.com/akaAvinash/tie/rules/28565822) is active with a PR-only override for `akaAvinash`. The owner records sign-off before using the approval override. GitHub auto-merge is enabled as a per-PR opt-in and CodeRabbit automatic review approval is configured in `.coderabbit.yaml`.
- CodeRabbit reviewed `1f463df` and requested changes on two points. The nullable API fields now validate null and valid objects separately. The placeholder labels health as a timestamped page-load result. The fix passed lint and build, 4 frontend unit tests, 8 pytest tests including 5 contract cases, and 4 Playwright cases. The PR requires fresh CodeRabbit review and CI for the follow-up commit.
- The follow-up commit `ead6a777a46a34d1cf47aebf1e24a3a91eca61fe` passed both jobs in [GitHub Actions run 46884239725](https://github.com/akaAvinash/tie/actions/runs/46884239725). The CodeRabbit re-review passed its check and reported zero new actionable comments. Both original threads were resolved. GitHub still showed the earlier `CHANGES_REQUESTED` review after that run.
- TIE Frontend and TIE Backend chats were created and are waiting for their handoffs. No feature work or feature worktrees have started.

Each follow-up entry records milestone, branch, PR URL, tested SHA, commands and outcomes, review state, deployment health if applicable, and remaining blockers. Keep credentials out of this file.
