# Pull request workflow

Open a PR against `main` for each change. `TIE build and tests` runs frontend lint, unit tests, build, backend pytest, and the desktop and mobile Playwright smoke tests. `TIE secret scan` checks Git history and checked-out files with Gitleaks. CodeRabbit independently reviews each PR and new pushes.

Address actionable CodeRabbit findings and confirm a fresh review on the latest head commit. Resolve conversations after their findings are addressed. Verify both CI jobs are green and obtain independent approval before merging. CodeRabbit can submit its own review after its comments are addressed.

The [required checks ruleset](https://github.com/akaAvinash/tie/rules/28565812) requires `TIE build and tests`, `TIE secret scan`, and `CodeRabbit` from their respective apps. It requires an up-to-date branch, a PR, and resolved review conversations, and blocks force pushes and branch deletion. This ruleset has an empty bypass list.

The [approval ruleset](https://github.com/akaAvinash/tie/rules/28565822) requires one approval and dismisses stale approvals. The repository owner `akaAvinash` can explicitly override this ruleset through a PR after recording sign-off against the reviewed commit. GitHub authors cannot approve their own PRs. Use auto-merge only for PRs that satisfy both rulesets through the standard approval path. An owner override should be performed by the owner in GitHub after verifying the checks and the latest CodeRabbit review.
