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

## Migrations

- During development, don't add migrations; fold model changes into each app's initial migration. docs/deploy.md § Migrations before the first production deploy says what that means for existing databases.
- Core is the one app with two initial migrations, and both belong to the initial set. Some core fields point at soccer models while soccer models point at core, so one migration per app would make a dependency cycle and Django splits core in two. A new core field that points at soccer (or at another app that depends on core) goes in core `0002_initial`; every other core change goes in `0001_initial`. Never add another numbered migration to any app.

## Tests in a feature PR

- Test each rule once, at the lowest level that can see it: pure function, then view, then browser. A browser test is only for what a view test cannot see (JS, focus, layout). Never assert the same rule at two levels.
- Do not add: a test per role for a new route's 403/404 (add the route to `core/tests/access_matrix_declarations.py` instead), "page renders" tests, template-wording tests, or a browser test of a shared widget on one more page (picklist, dialog, calendar toolbar).
- Parametrize near-copies, and vary one axis at a time (no full cross-product).
- Build the world once: use the `conftest.py` fixtures (`tournament`, `league`, `stage`, `host_client`, `client_for`) and the access matrix `World`. Do not commit a big fixture per test: CatiGoal tests use the trimmed feed (`soccer/tests/catigoal_fixtures.py`; `full=True` only for a smoke import or a test that counts what a whole feed holds, and `keep=` for the rows a test needs). A test slower than 0.5 s on CI says why in its docstring.
- Review rounds extend the feature's own test file. No new `*_regressions.py` or `*_review_fixes.py`, and no importing fixtures from another test module (move them to `conftest.py` or `tests/helpers.py`).
- A PR that adds more than 30 tests names, in its body, the existing tests it made redundant, and deletes them.
