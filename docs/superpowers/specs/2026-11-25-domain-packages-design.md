# Domain packages and a file size limit

Date: 2026-11-25

## Why

The code is hard to find your way around. `core` has about 100 modules in
one flat directory and `soccer` about 60. Related modules are tied together
only by a name prefix (`calendar_*`, `publish_*`, `team_event*`, `mail_*`).
Twenty-seven hand-written files are longer than 1,000 lines. Nothing
describes the layout as it is today.

The reader this is for is a code contributor, human or agent, who opens the
repository and needs to find where a feature lives.

## Goals

- A contributor can find a feature's code by opening one directory.
- No hand-written source file is longer than 1,000 lines, except for a short
  list of named exceptions, each with a reason. CI enforces this.
- One page (`docs/ARCHITECTURE.md`) says what each package is for.

## Non-goals

- Changing behaviour. URL names, JSON API shapes, templates, model tables and
  migration state stay as they are.
- Making `core` independent of the sport apps. Today 49 `core` files import
  `soccer`. That is a follow-up project with its own design.
- Splitting `core` into several Django apps.
- Cutting duplicated test setup. Test files are split to meet the size limit,
  not rewritten.
- Regrouping `core/tests/` and `core/views/` to mirror the new packages.

## Anti-goals

- Compatibility shims at the old import paths. Two names for one module is
  worse than the flat list.
- Logic in a package's `__init__.py`. Packages are directories; code lives in
  named modules.

## Approaches considered

1. **Regroup by domain inside the existing apps (chosen).** File moves and
   import rewrites only. App labels do not change, so there are no schema
   migrations. Easy to review and to undo.
2. **Fix the dependency direction first.** Sports register what they provide
   with `core`, and CI enforces the direction. The largest gain, but it
   changes behaviour-carrying code in about 78 files and is hard to design
   while `core` is a flat list. Deferred to a follow-up.
3. **Split `core` into separate Django apps.** Moving models between apps
   needs state-only migrations run against production data. Rejected: most of
   the gain comes from approach 1 without that risk.

The user picked approach 1 now and approach 2 later, and set the 1,000-line
limit.

## Design

### The move is a script

`scripts/regroup.py` holds one table, `old module -> new module`, and does the
whole move: `git mv` for the files, then a rewrite of every reference (imports,
dotted strings in settings and `mock.patch`, file paths in docs and CI). The
tree it produces is the pull request.

Three large pull requests are open against `core` and `soccer` (#554, #557,
#559; 300+ files each). A hand-made move would conflict with all of them. With
a script, whichever side lands second re-runs it: it skips modules that have
already moved and still rewrites references to old names. The script is
deleted once those branches have landed.

Old migrations import a few of the moved modules (`core.migration_audit`,
`core.mail_models` and others). The script rewrites those import paths. The
migrations' operations are untouched, and `makemigrations --check` must report
no changes.

### Rule for what moves

A module that belongs to one domain moves into that domain's package. A module
that many domains build on stays at the top level of the app. For `core` the
top level keeps: `models`, `admin`, `apps`, the URL modules, `roles`, `scopes`,
`mixins`, `visibility`, `archive`, `archive_views`, `concurrency`, `audience`,
`regions`, `affiliation`, `sports`, `league_catalog`, `stage_summary`, `ids`,
`numbering`, `csv_safe`, `shorturl`, `health`, `storage`, `ratelimit` and
`logging_filters`.

### `core` packages

| Package | Holds |
|---|---|
| `calendar` | the calendar page, its rows, filters, moves, table hours |
| `team_events` | calendar events: models, writes, categories, planning, notify |
| `teams` | team schedule, contacts, contact kinds, team CSV import |
| `mail` | mail models, recipients, saved texts, views, HTML helpers |
| `notifications` (exists) | gains reminders and the notification models |
| `publish` | publish state, items, bar, notice |
| `activity` | audit writes, tags, backfill, the Activity page |
| `setup` | wizard, templates, copy a tournament, breaks, to-do engine |
| `volunteers` | volunteer models, roles, requests, join links, CSV import |
| `referees` | referee import, calendar, schedule buckets |
| `fields` | field types, routes, batch create |
| `ical` (exists) | gains the iCal models |
| `web` | navigation, crumbs, context processors, widgets, CRUD bases |

The exact table is `MOVES` in `scripts/regroup.py`. `soccer` gets the same
treatment with its own table (scheduling, ranking, publishing, calendar,
stages), written after the `core` move is green.

Models move with their domain (`core/mail/models.py`). `core/models.py` keeps
importing them, so the app registry and `from core.models import X` are
unchanged.

### File size limit

A check in the `lint` job fails when a tracked `.py`, `.html`, `.js` or `.css`
file is longer than 1,000 lines. Migrations and vendored files are excluded.
Exceptions are listed in the check (`scripts/check_file_size.py`) with a reason
each. Test files count.

The 27 files over the limit today are split along the seams they already have
(for example `core/team_events.py` into busy time, warnings and writes;
`core/models.py` into a `models/` package that re-exports the same names).
Until a file is split it sits on the check's `TO_SPLIT` list with its current
length, which it may not exceed.

### Order of work

1. `core` regroup, `docs/ARCHITECTURE.md`, and the size check with today's
   over-limit files listed so that none grows and no new one appears.
2. `soccer` regroup.
3. The Python source files over the limit.
4. Test files over the limit.
5. The JS and CSS files over the limit (`rcj-theme.css`, the two map editors,
   `calendar_app.js`). There is no bundler, so a split means more `<script>`
   and `<link>` tags; this step is last because it is the only one a browser
   can notice.

Each step is its own pull request and leaves the suite green.

## Verification

- The full test suite, including the `sweep` tests, passes before and after
  with the same counts.
- `ruff check`, `ruff format --check`, `manage.py check` and
  `makemigrations --check --dry-run` are clean.
- A grep for every old module name returns nothing outside the dated design
  records and the script itself.

## Calls made here, not by the user

- Domain-local models rather than one central `core/models/` directory, so a
  domain reads as one folder.
- The package is `volunteers`, not `people`, because #559 adds
  `core/people.py`.
- Dated specs and plans under `docs/superpowers/` are not rewritten.
- The top-level list above.

## Left to the builder

- Module names inside each package where the table needs adjusting.
- Where to cut each oversized file.

## After merging main (2026-11-26)

Main gained the unified calendar (#554), people and roles (#559), team home
(#558) and nightly sweeps (#569). The merge took main's files and re-ran
`scripts/regroup.py` with this table change:

- Dropped, deleted on main: `core.calendar`, `core.team_events_calendar`,
  `core.models_volunteer`, `core.volunteer_requests`, `core.builtin_roles`,
  `core.field_routes`.
- The `volunteers` package is now `people`: #559 replaced volunteers with
  people, so the reason for avoiding the name is gone. `core.people` moves to
  `core.people.service` (as `core.team_events` did), `core.models_people` to
  `core.people.models`, and `applications`, `people_nav` (`nav`),
  `slot_manager`, `volunteer_peers` (`peers`), `csv_import_volunteer`
  (`csv_import`), `default_roles` and `join_links` join it.
- `calendar` gains `calendar_feed` (`feed`), `api_replies` and `busy`;
  `team_events` gains `team_events_feed` (`feed`); `fields` gains `locations`.
- The `isort: off` pin in `core/models.py` is gone: with the people models
  named `core.people.models`, the sorted order already loads them before
  `core.shorturl`, and either order imports.
- `TO_SPLIT` lists 28 files with their lengths after the merge.
