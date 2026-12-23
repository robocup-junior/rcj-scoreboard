# RCJ Scoreboard

Tournament manager for [RoboCupJunior](https://junior.robocup.org/) —
schedules, fixtures, scoring, standings, and robot inspection. Soccer
first, extensible to Rescue/OnStage.

Built with Django 6 on Python 3.14, managed with [uv](https://docs.astral.sh/uv/).
House style matches its sibling, [rcj-slot-manager](https://github.com/robocup-junior/rcj-slot-manager).

## What it does

A tournament Host configures everything and hands out staff roles (committees,
referees, inspectors, reviewers) who run the event day-to-day:

- **Tournaments, leagues, stages** — Region → Tournament → League
  (Soccer Infrared / Vision, Entry 1:1 Standard Kit / Infrared) →
  Stage, with per-stage soccer configuration.
- **Fixture generation** — Round Robin (incl. 1–2-team groups with
  phantom byes), Swiss (round-at-a-time, hard no-rematch invariant),
  and Single Elimination (bye materialisation, optional third place).
- **Scheduling** — one calendar for every sport with locations (fields,
  rooms, set up on the per-sport Fields & rooms page), people on every
  item (referees, judges, interviewers), moving matches, runs and
  calendar items by drag and drop (also in the small calendar on each
  match, run and calendar item page), field/referee availability,
  greedy auto-place with conflict validation, schedule templates.
- **Results entry** — per-match form and a fast results-entry grid for
  paper scoresheets, with optimistic locking, reopen flow, and a JSON
  endpoint for the (planned) Android referee app.
- **Standings** — full tiebreaker chain with deterministic fallback,
  per-stage and per-league.
- **Robot inspection** (shared `inspection/` app for soccer and rescue) — a
  site checklist library copied per tournament, per-league inspection points
  (once, daily, before each match or run), robots per team, recorded
  inspections with measured criteria, robot and team photos (served through
  an authorization-checked view), a "Due today" list, and block or warn
  before a match or run. Soccer adds the tournament-wide module (MAC)
  registry. `seed_inspection_demo --slug <tournament>` fills a dev tournament.
- **Volunteer manager** — volunteer profiles (gender, age, country, English,
  past events, wishes in their own words, sport). Volunteers get the app's staff
  roles directly (the same grant the People pages make) plus host-made custom
  roles that are labels only (`<league abbrev> <name>`; no league = general).
  Assignments autosave from a table or grid, with staffing statistics; manual
  entry or CSV import (template, preview-then-confirm, an `id` column updates
  instead of duplicating).
- **Auth & audit** — passwordless magic-link login
  ([django-sesame](https://github.com/aaugustin/django-sesame)), site/region
  admins and tournament hosts, plus six hardcoded staff roles granted per
  tournament (Rescue committee, judge and document reviewer; Soccer committee,
  referee and robot inspector), and
  [django-auditlog](https://github.com/jazzband/django-auditlog)
  trails on everything that matters.

The full product spec lives in
[`docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md`](docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md);
the UI design language in [`docs/DESIGN.md`](docs/DESIGN.md). Existing
CatiGoal tournaments can be imported wholesale — the operator's guide
is [`docs/catigoal.md`](docs/catigoal.md). What the app keeps about
people, and the open questions on retention, are in
[`docs/data-protection.md`](docs/data-protection.md).

## Application flow

The areas of the website and how people reach them. Open the image for the full chart:
every page, the journeys between them and who can use each page.

[![Application flow overview: the areas of the website and how people reach them](docs/flow/scoreboard-flow-overview.svg)](docs/flow/scoreboard-flow.drawio.svg)

Download [`docs/flow/scoreboard-flow.drawio`](docs/flow/scoreboard-flow.drawio) (diagrams.net also
opens the full-chart `.drawio.svg`) and open it at [diagrams.net](https://app.diagrams.net/) with
File → Open From → Device. To update it, edit it there and export again as `.drawio.svg`
(File → Export as → SVG, tick "Include a copy of my diagram"), save the `.drawio` beside it, and
update the "Last updated" line in its title block; or regenerate the full chart and this overview
together with the local generator if you have it. The overview is not editable: change it in the
generator.

## Repository layout

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the apps, the packages inside
`core` and the conventions.

## Getting started (local development)

Requirements: Python 3.14, [uv](https://docs.astral.sh/uv/getting-started/installation/) and
PostgreSQL 16. Some migrations use Postgres functions, so SQLite does not work.

```sh
git clone https://github.com/robocup-junior/rcj-scoreboard.git
cd rcj-scoreboard
cp .env.example .env        # dev defaults: DEBUG=1, the compose Postgres, console email
docker compose up -d db     # or point DATABASE_URL in .env at your own Postgres
uv sync
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Login emails print to the console with the default
`EMAIL_BACKEND`; the magic link logs you in.

### Demo data

`seed_demo` builds a synthetic soccer tournament ("Demo Open 2027") for manual
testing and screenshots: four leagues with teams and contacts, eight tables,
referees, a host account and one Swiss stage per league with round 1 generated
and auto-placed.

```sh
uv run python manage.py seed_demo                 # create or top up; safe to re-run
uv run python manage.py seed_demo --reset         # delete and rebuild (asks first; --yes skips)
uv run python manage.py seed_demo --slug my-demo  # another slug
```

Log in as `demo-host@example.org` through the magic link (it prints to the console).
It refuses to run with `DEBUG` off unless you pass `--force`, and `--reset` only
ever deletes a tournament that `seed_demo` itself created.

For the separate onboarding walkthrough dataset (accounts, volunteer and organizer
requests, and a tournament still being set up), run `uv run python manage.py
seed_onboarding_demo`. It only runs with `DEBUG` on; the demo accounts use the
documented password printed by the command.

### Docker-based development

`compose.yml` runs the same app against Postgres 16 plus a
[maildev](https://github.com/maildev/maildev) SMTP sink (web UI on
[http://localhost:1080](http://localhost:1080)):

```sh
docker compose up
```

This is **dev only** — it hardcodes throwaway credentials and runs
`runserver` against the bind-mounted tree. Production is a separate
stack (below).

## Tests and linting

```sh
uv run pytest -n auto --dist loadgroup   # the suite without sweeps, parallel; CI runs it nightly
uv run pytest -n auto -m sweep   # only the sweeps
uv run ruff check .
uv run ruff format --check .
uv run python scripts/check_file_size.py
uv run python manage.py makemigrations --check --dry-run
```

Pre-commit hooks (`.pre-commit-config.yaml`, run by
[prek](https://github.com/j178/prek); enable them once with
`uv run prek install`) run ruff and hygiene
checks on every commit. CI does not run on pushes or pull requests: it runs
once a night on `main` (`.github/workflows/ci.yml`), so run the gate above and
`uv run pytest` before asking for a review, and record the run on Prehistoriq
(see [CONTRIBUTING.md](CONTRIBUTING.md)). The exhaustive route sweeps, link crawls,
the glossary scan and migration tests (marker `sweep`, set in `conftest.py`) are
deselected by default and run nightly in
`.github/workflows/sweeps.yml`; run them yourself with `-m sweep` after changing routes,
permissions, navigation, user-facing wording or migrations.

### Running only the affected tests

While you work, `scripts/impact-run.sh` runs only the tests that your changes can affect:

```sh
bash scripts/impact-run.sh               # changes since the merge-base with origin/main
bash scripts/impact-run.sh HEAD~3        # or since another commit: here, the last three
bash scripts/impact-run.sh origin/main -x  # further arguments go to pytest
```

It needs a map of which code and templates each test uses. The first run for a merge-base
records one: a full run with per-test coverage (about twice the normal time) in a temporary
worktree at that commit, kept in `~/.cache/rcj-impact/maps/`. Later runs for the same base reuse
it, from any worktree; a map this version of the tool cannot use is recorded again. Recording
needs PostgreSQL, since some migrations use Postgres functions: it takes `DATABASE_URL` from the
environment, else from the checkout's `.env`, and keeps no map in which most tests failed. The
script waits while another pytest runs on the machine (`IMPACT_WAIT=0` skips that wait). On
macOS and Linux it uses `python3` to lock the cache. Set `IMPACT_WORKERS` to limit workers for
both recording and selection. A relative `IMPACT_CACHE` path starts in the directory where you
run the script.

The selected run compares your working tree (commits, edits and new files) with the base. It
keeps the tests that ran a changed function or rendered a changed template, every test the map
does not know (tests skipped while recording count as unknown), and changed test files in full.
A changed decorator also selects, in full, the test files of the tests that ran its function: a
test the decorator turned away never reached the function body. A change to a file that the
`run = "all"` rule in `tests/impact_rules.toml` lists runs everything, and so does a selection of
more than 60% of the tests. Other non-Python files follow the other rules there; a file no rule
covers runs everything. A change in a file with a `functools.cache` function, or to a
function called from module-level code or `AppConfig.ready`, selects more tests, and code run by
a module- or session-scoped fixture counts for every test that requests it. The map is recorded
under the `-m 'not sweep'` from `addopts`, so it holds no `sweep` test: they stay deselected as
in a plain run, and with `-m ""` all of them run. Browser tests never run. The selection and
what each changed file selected are written to `~/.cache/rcj-impact/state/`.

The plugin also works without the script: `uv run pytest --impact-record -n auto` records
`.impact/map.json.gz` on a clean checkout, `uv run pytest --impact -n auto` runs the tests
affected since it, and `uv run python -m tests.impact select` prints the choice without running
it. To add tests the map cannot know about, use `--impact-also <file, folder or test id>`,
`--impact-also-k <expression>`, or a line in `.impact/extra.txt` (`-k <expression>` lines work
there too).

**A selected run is a progress signal, not a gate.** It can miss failures that coverage
cannot see: code that runs at import time, behaviour reached through a name in a string, a
template that no test in the suite renders, or a data file without a rule. CI runs the full
suite only at night on `main`, so run it yourself before you ask for a review (CONTRIBUTING.md
§ Run the checks yourself). When a selected run misses a failure, add a rule to
`tests/impact_rules.toml`.

Test settings notes: `[tool.pytest_env]` in `pyproject.toml` pins a
test secret key, `testserver` host, and the plain static-files backend
(the WhiteNoise manifest backend needs a `collectstatic` run that test
environments don't have).

The tests use the Postgres in `DATABASE_URL`, with one `test_*` database
per xdist worker, kept between runs by `--reuse-db`. New
migrations apply on their own; add `--create-db` after editing or
rolling back a migration, or when a flushed database misses
data-migration rows. A test database kept from before the migration reset (#556) fails
on a migration it already applied; run once with `--create-db`.

### Browser smoke tests

`tests/browser/` holds a few Playwright tests (magic-link login, league page and Progress,
Enter results, stage schedule; each also fails on any browser console error). They are
excluded from `uv run pytest` and need a real browser, so they run inside the official
Playwright image through one script, with Docker or Podman and nothing installed on the host:

```sh
scripts/browser-tests.sh                    # starts a throwaway Postgres, runs all four
scripts/browser-tests.sh -k enter_results   # extra arguments go to pytest
BROWSER_WORKERS=2 scripts/browser-tests.sh  # default 4 pytest-xdist workers; -n 0 for one process
```

Each worker has its own database, live server and browser, so tests must not share state.
The test database is built from the models (`--no-migrations`), so data that migrations seed
is not there, nor are the triggers that migrations add; migrations are tested by the main suite.

On failure, a screenshot and the HTML of every page land in `test-results/browser/`. Run with
`BROWSER_TRACE=1` to record a Playwright trace as well
(`npx playwright show-trace <file>.trace.zip`, or trace.playwright.dev).

How it works: the script creates a container from
`mcr.microsoft.com/playwright/python:v<version>-noble`, copies the working tree in with
`docker cp`, installs the dependencies with `uv sync --group browser`, and runs pytest. The
tests use pytest-django's `live_server` and the factories in the same process as the browser,
so the server, the browser and the seed data share one container and `localhost`; only Postgres
is a second container, reached by IP on a shared network. The checkout is copied rather than
bind-mounted because the CI runner is itself a container, so a bind-mount path would be
resolved on the Portainer host. To bump Playwright, change `PLAYWRIGHT_VERSION` in the script
and `playwright==` in the `browser` group of `pyproject.toml` together, then `uv lock`.

The nightly CI run on `main` runs this as the `browser-smoke` job in
`.github/workflows/ci.yml`, with `continue-on-error: true` for now: a failure shows in the
run but does not turn it red.

## Production deployment

Production runs as a Portainer stack — gunicorn behind a
TLS-terminating reverse proxy, Postgres 16, WhiteNoise-compressed
static files baked into the image, named volumes for the database and
uploaded robot photos, and a `/healthz/` probe wired into the Docker
healthcheck. Every merge to `main` redeploys right away via the stack
webhook. The tests run at night, after the deploy.

**The step-by-step guide is [`docs/deploy.md`](docs/deploy.md).** The
moving parts:

| File | Role |
|---|---|
| `Dockerfile` | Multi-stage production image (non-root, build-time collectstatic) |
| `docker-compose.portainer.yml` | The stack: `web` + `db` + volumes + healthchecks |
| `.env.portainer.example` | Every environment variable the stack needs |
| `scripts/start-web.sh` | Container entrypoint: wait for DB → migrate → gunicorn |
| `.github/workflows/deploy.yml` | POSTs to the Portainer webhook on every push to `main` |

The settings module carries production-safety tripwires: with
`DEBUG=False` it refuses to boot on the dev secret key, `*`/loopback
`ALLOWED_HOSTS`, and similar ship-dev-config-by-accident mistakes.

## Conventions

- **Conventional Commits** (`feat:`, `fix:`, `chore:`, …) with bodies
  that explain motivation and implementation.
- **Design-spec driven**: larger features start as a spec under
  `docs/superpowers/specs/` and are tracked as GitHub issues generated
  from the spec's acceptance criteria.
- **Server-rendered HTML** with a small, token-based CSS design system
  (`docs/DESIGN.md`) — no JS framework.
- **Model-level invariants**: anything that must hold gets a DB
  constraint and/or a `clean()` enforced from `save()`, not just form
  validation.

## License

Apache License 2.0; see [LICENSE](LICENSE). Third-party code and assets
bundled in this repository keep their own licenses, listed in
[NOTICE](NOTICE).
