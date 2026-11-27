# rcj-scoreboard (agent instructions)

## Issues and PRs

- Claim an issue before writing any code for it: assign it to the logged-in GitHub user (`gh issue edit N --add-assignee @me`), so it's obvious who took what.
- When picking what to work on, look at unassigned issues first (`gh issue list --search "no:assignee"`). Leave issues assigned to someone else alone, unless you were told to take that issue; then add yourself as well.
- When you open a PR (draft or not), link every issue it covers with `Closes #N` (fully done) or `Refs #N` (partly done), one keyword per issue: `Refs #1` and `Refs #2`, not `Refs #1, #2`. Mention issues you are not working on without a keyword (`see #N`), or they get assigned to you too.
- As a safety net, `.github/workflows/assign-linked-issues.yml` assigns a PR's linked issues to its author (see the file for when it runs). It never unassigns anyone.

## Filters and tables

- New filters and tables must follow docs/DESIGN.md § Filters and tables.

## Code layout

- docs/ARCHITECTURE.md says where code lives. Put a new module in its domain's package, not at the top level of an app.
- A source file is at most 1,000 lines (`scripts/check_file_size.py`, run in CI).
