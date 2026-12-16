# rcj-scoreboard (agent instructions)

## Issues and PRs

- Claim an issue before writing any code for it, so it's obvious who took what: with write access, assign it to the logged-in GitHub user (`gh issue edit N --add-assignee @me`); without it, comment on the issue that you are taking it.
- When picking what to work on, look at unassigned issues first (`gh issue list --search "no:assignee"`). Leave issues assigned to someone else alone, unless you were told to take that issue; then add yourself as well.
- When you open a PR (draft or not), link every issue it covers with `Closes #N` (fully done) or `Refs #N` (partly done), one keyword per issue: `Refs #1` and `Refs #2`, not `Refs #1, #2`. Mention issues you are not working on without a keyword (`see #N`), or they get assigned to you too.
- As a safety net, `.github/workflows/assign-linked-issues.yml` assigns a PR's linked issues to its author (see the file for when it runs). It never unassigns anyone.
- CI does not run on pull requests. Before asking for a review, run the checks in CONTRIBUTING.md § Run the checks yourself, and save the run on the pull request's Proof stone on Prehistoriq (CONTRIBUTING.md § Record your check run on Prehistoriq).

## Filters and tables

- New filters and tables must follow docs/DESIGN.md § Filters and tables.

## Code layout

- docs/ARCHITECTURE.md says where code lives. Put a new module in its domain's package, not at the top level of an app.
- A source file is at most 1,000 lines (`scripts/check_file_size.py`, run in CI).

## Data model changes

- A data model change (a new model with a foreign key path to a tournament, or a new, renamed or removed field of an exported model) updates the tournament export in the same change: export the model or field in `_FIELDS` in `core/setup/tournament_export.py`, or list it in `_LEFT_OUT` next to it with a reason. Soccer and Rescue models use `FIELDS` and `LEFT_OUT` in their own `tournament_export.py`.
- `test_every_tournament_model_is_exported_or_left_out` and `test_every_field_of_an_exported_model_is_exported_or_left_out` (`core/tests/test_tournament_export.py`) fail until you do.

## Migrations

- Production runs every migration, so a model change gets a new migration (`uv run python manage.py makemigrations`). Never edit, fold or delete a migration that is on `main`.

## Tests in a feature PR

- Test each rule once, at the lowest level that can see it: pure function, then view, then browser. A browser test is only for what a view test cannot see (JS, focus, layout). Never assert the same rule at two levels.
- Do not add: a test per role for a new route's 403/404 (add the route to `core/tests/access_matrix_declarations.py` instead), "page renders" tests, template-wording tests, or a browser test of a shared widget on one more page (picklist, dialog, calendar toolbar).
- Parametrize near-copies, and vary one axis at a time (no full cross-product).
- Build the world once: use the `conftest.py` fixtures (`tournament`, `league`, `stage`, `host_client`, `client_for`) and the access matrix `World`. Do not commit a big fixture per test: CatiGoal tests use the trimmed feed (`soccer/tests/catigoal_fixtures.py`; `full=True` only for a smoke import or a test that counts what a whole feed holds, and `keep=` for the rows a test needs). A test slower than 0.5 s on CI says why in its docstring.
- Review rounds extend the feature's own test file. No new `*_regressions.py` or `*_review_fixes.py`, and no importing fixtures from another test module (move them to `conftest.py` or `tests/helpers.py`).
- A PR that adds more than 30 tests names, in its body, the existing tests it made redundant, and deletes them.
