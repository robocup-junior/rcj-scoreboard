# rcj-scoreboard (agent instructions)

## Issues and PRs

- Claim an issue before writing any code for it, so it's obvious who took what: with write access, assign it to the logged-in GitHub user (`gh issue edit N --add-assignee @me`); without it, comment on the issue that you are taking it.
- When picking what to work on, look at unassigned issues first (`gh issue list --search "no:assignee"`). Leave issues assigned to someone else alone, unless you were told to take that issue; then add yourself as well.
- When you open a PR (draft or not), link every issue it covers with `Closes #N` (fully done) or `Refs #N` (partly done), one keyword per issue: `Refs #1` and `Refs #2`, not `Refs #1, #2`. Mention issues you are not working on without a keyword (`see #N`), or they get assigned to you too.
- If you forget to claim one, `.github/workflows/assign-linked-issues.yml` assigns a PR's linked issues to its author (see the file for when it runs). It never unassigns anyone.
- CI does not run on pull requests, so before asking for a review, run what the nightly CI would run: the checks in CONTRIBUTING.md § Run the checks yourself. Prehistoriq (prehistoriq.com) shows each pull request with a set of answers called stones; the Proof stone shows what ran and what passed. Save your check run there (CONTRIBUTING.md § Record your check run on Prehistoriq).
- If you do not use Prehistoriq, comment on the pull request which checks you ran and the commit they ran on. After you push more commits, run the checks again and post a new comment.
- Effects that cannot be taken back by nature (emails sent, files downloaded) are always marked as accepted on the Undo stone. They do not block a PR from going ahead.

## Filters and tables

- New filters and tables must follow docs/DESIGN.md § Filters and tables.

## Dates and times

- Dates and times must follow docs/DESIGN.md § Writing style: month names, the tournament's zone, and the zone named with every time.

## Texts on translated pages

- A new or changed text on a page listed in `core/i18n/pages.py` is marked for translation (docs/TRANSLATING.md). `core/tests/test_translations.py` fails until it is.

## Forms and pages that save

- Every form or page that saves an edit uses the shared check in `core/concurrency.py`, including the ones you add. Project model forms inherit `core.concurrency.ModelForm`; other editors call `check_token` before they write (docs/ARCHITECTURE.md § Saving an edit form). A save made over a newer edit is refused with a 409 that says who changed it, keeps what the person typed, and links the newest version in a new tab. Only game events from the referee app keep their own check (`expected_feeder_version`).

## Code layout

- docs/ARCHITECTURE.md says where code lives. Put a new module in its domain's package, not at the top level of an app.
- A source file is at most 1,000 lines. Run `scripts/check_file_size.py` yourself; CI runs it only at night.

## Data model changes

- A data model change (a new model with a foreign key path to a tournament, or a new, renamed or removed field of an exported model) updates the tournament export in the same change: export the model or field in `_FIELDS` in `core/setup/tournament_export.py`, or list it in `_LEFT_OUT` next to it with a reason. Soccer and Rescue models use `FIELDS` and `LEFT_OUT` in their own `tournament_export.py`.
- `test_every_tournament_model_is_exported_or_left_out` and `test_every_field_of_an_exported_model_is_exported_or_left_out` (`core/tests/test_tournament_export.py`) fail until you do. They run nightly: check with `uv run pytest -m sweep core/tests/test_tournament_export.py`.

## Migrations

- Every merge to `main` redeploys production, and `scripts/start-web.sh` runs `migrate` when the container starts, so a model change gets a new migration (`uv run python manage.py makemigrations`). Never edit, fold or delete a migration that is on `main`, and do not put a model change into `0001_initial` instead of a new migration.
- A PR without a model change adds no migration. A PR with model changes adds at most one migration per app it changes (Django keeps migrations per app, so a PR that changes two apps has two files, one in each).
- A PR's own migrations are not on production until it merges, so edit or squash them while the PR is open: every later model change in the PR goes into that one file per app.
- Do not squash migrations on `main` or reset the migration history. Production has already applied the migrations on `main`, and each merge deploys without anyone watching, so `migrate` has to succeed on that database with no manual step. The last reset (#556) needed a hand edit of `django_migrations` (docs/deploy.md § Notes for the migration reset release).
- Before a PR with a migration is merged, merge `main` into the branch and run `uv run python manage.py makemigrations --check --dry-run`. If `main` gained a migration in the same app, renumber yours and point its `dependencies` at the latest migration on `main` (yours is not on `main` yet, so you may edit it). Do not add a merge migration. Two migrations with the same parent stop `migrate` at container start, and the container restarts in a loop.
- A migration has to apply to a database that already has rows. Give a new non-null column a default, or add it nullable, fill it, and make it non-null in that same migration, not in a later one. On Postgres, doing all three in one migration fails only when the fill queues deferred foreign key checks on the same table, for example when it changes a foreign key column. A `RunPython` has to work with existing rows and with none. If you added or changed a migration, run `uv run pytest -m sweep core/tests/test_audit_migrations.py`: it fails when a data migration does not write its audit entry (`core.activity.migration_audit.summary`).
- Revert a PR with a migration by rolling forward, never with `git revert` or GitHub's Revert button. Those delete a migration that is on `main` and leave the database ahead of the code, because `migrate` at container start only runs forward. Open a new PR that restores the old code and adds a migration undoing the schema change (re-add a dropped column with a default or as nullable, rename it back, drop an added table). The reverted migration stays on `main`, and the deploy's forward `migrate` gives the old code its schema with no manual step. This is the only way back: the stack builds `main` (`build: .` in `docker-compose.portainer.yml`, no image tag), so never point it at an older commit. So a PR may drop or rename a column in the same merge that stops using it. This revert does not restore the values of a dropped column. That is acceptable while production holds no results of record, the condition of the next bullet; a maintainer revisits this bullet when that one changes.
- A migration may be irreversible (no reverse operation, or `RunPython` without `reverse_code`), because production has no data that has to be preserved. That stays true until we run tournaments whose results are of record; a maintainer then changes this bullet by hand, and from then on every migration needs a reverse.

## Text that agents post to GitHub or Prehistoriq

- As an agent, run every text you post to GitHub or Prehistoriq through the writing skill that `p9q writing` names, and follow its instructions. `p9q` is the Prehistoriq command-line tool (CONTRIBUTING.md § Record your check run on Prehistoriq). The rule covers pull request and issue titles and bodies, comments, review comments, replies, the commit messages you push (they end up on `main`), and Prehistoriq reports, shapes and stone answers. No exceptions, not for a one-line reply or an edit of text already posted.
- If the writing check cannot run, post nothing, even where `p9q` allows posting the text marked `unavailable`. Stop and tell the person who gave you the task, with the setup fix that `p9q` suggests. Unchecked text does not go where people are expected to read it.

## Tests in a feature PR

- Test each rule once, at the lowest level that can see it: pure function, then view, then browser. Write a browser test only for what a view test cannot see (JS, focus, layout). Never assert the same rule at two levels.
- Do not add: a test per role for a new route's 403/404 (add the route to its area's part in `core/tests/access_matrix_declarations/`, or a new part module, instead), "page renders" tests, template-wording tests, or a browser test of a shared widget on one more page (picklist, dialog, calendar toolbar).
- Parametrize near-copies, and vary one axis at a time (no full cross-product).
- Reuse the shared test data instead of building your own: the fixtures in the root `conftest.py` (`tournament`, `league`, `stage`, `host_client`, `client_for`) and the access matrix `World` (`core/tests/access_matrix_helpers.py`).
- Do not commit a big fixture per test. Tests of the CatiGoal import (`soccer/catigoal`, which reads CatiGoal's public JSON feed) use the trimmed feed from `soccer/tests/catigoal_fixtures.py`, about a dozen rows. Pass `keep=` with the match numbers a test needs. Use `full=True` only for a smoke import or a test that counts what a whole feed holds.
- A test that takes longer than 0.5 s in the nightly CI run says why in its docstring.
- Tests you add after review comments go in the feature's own test file. Do not create `*_regressions.py` or `*_review_fixes.py` files, and do not import fixtures from another test module; move them to `conftest.py` or `tests/helpers.py`.
- A PR that adds more than 30 tests lists in its body the existing tests it made redundant, and deletes them.
- Before a PR is finished, fold its new tests into the existing ones, mark them `sweep`, or remove them, by the rules in docs/TESTING.md § New tests follow the same rules, so the default run does not grow back.
