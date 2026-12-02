# Pull request workflow

Open a PR against `main` for each change. `TIE build and tests` runs frontend lint, unit tests, build, backend pytest, and the desktop and mobile Playwright smoke tests. `TIE secret scan` checks Git history and checked-out files with Gitleaks. CodeRabbit independently reviews each PR and new pushes.

Address actionable CodeRabbit findings and confirm a fresh review on the latest head commit. Resolve conversations after their findings are addressed. Verify both CI jobs are green and obtain independent approval before merging. If CodeRabbit supplies a suitable check, require the observed check name and bind it to the CodeRabbit app when GitHub supports that. Otherwise, the independent reviewer must verify the latest-commit CodeRabbit review and record the resolution before merge.

On `main`, enforce a pull request with at least one independent approval, dismiss stale approvals on new commits, require resolved conversations and observed status checks, require an up-to-date branch, prevent direct bypasses and force pushes, and restrict deletions. Enable auto-merge only after these protections have been verified. The private repository's current GitHub plan blocks both branch protection and repository rulesets. Keep PRs unmerged while that is unresolved.
