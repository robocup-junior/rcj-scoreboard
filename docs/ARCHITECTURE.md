# Where the code lives

A map for someone opening the repository for the first time. For what the
terms mean see [GLOSSARY.md](GLOSSARY.md); for the UI rules see
[DESIGN.md](DESIGN.md).

## Apps

| App | What it is |
|---|---|
| `core` | Everything a tournament has whatever the sport: tournaments, leagues, stages, teams, fields, people and roles, the calendar, mail, publishing, setup. |
| `soccer` | Soccer fixtures, scheduling, results, standings, referees and the referee app API. |
| `rescue` | Rescue runs, judging, maps and ranking. |
| `inspection` | Robot inspection, shared by soccer and rescue. |
| `documents` | Documents teams hand in, and their review and ranking. |
| `rcj_scoreboard` | Django settings and the root URL configuration. |

The sport apps build on `core`. `core` also reaches into the sport apps in
places (the calendar, publishing and the to-do list ask each sport what it
has). That is known and is to be untangled; do not add to it.

## Saving an edit form

Use `core.concurrency.ModelForm` for user-facing model forms. Existing
records get a hidden token automatically. The generic `crud/form.html`
includes it. A hand-built layout should render `{{ form.token }}` with
the other hidden inputs and include `_error_summary.html` for conflicts.
Keep the bound form on errors so the draft and first token stay together.

The default snapshot covers model fields present on the form. Include
renamed fields in `token_extra_fields` and extend `token_values` for
related data saved by the same action. Validate and write under the same
transaction, normally with `TournamentLockedPostMixin`. A form over a
versioned row uses `TokenFormMixin` with `token_field = "version"`.
Versioned commands use `check_token` (`check_tokens` for a list) under
their lock; a match result, written without a row lock, also repeats the
version in its UPDATE (`commit_match_result_cas`). A custom editor can
compare a `snapshot_token` on its own payload with `posted_token_matches`.
The match game-event feed has its own rules.

## Inside `core`

A module that belongs to one domain lives in that domain's package. A module
that many domains build on sits at the top level.

| Package | What it holds |
|---|---|
| `activity/` | The audit trail: writing entries (`audit`), tagging them, and the Activity page. |
| `calendar/` | The calendar page: where its items come from (one provider per kind), filters, drag and drop, the busy check, table hours. |
| `team_events/` | Calendar items such as breaks and ceremonies: models, writes, categories, planning, their calendar provider. |
| `teams/` | What belongs to a team: contacts, contact kinds, CSV import, its schedule. |
| `mail/` | Composed mail: models, recipients, saved texts, views. |
| `notifications/` | Automatic notices and reminders: rules, planner, outbox, opt-in. |
| `publish/` | Working and published values, the publish bar and the publish pop-up. |
| `setup/` | The setup wizard, setup templates, copying a tournament, the to-do list. |
| `people/` | People and their roles: the one path to give and take roles, volunteer applications, join links, CSV import. |
| `referees/` | Referee import, the referee calendar, a referee's schedule. |
| `fields/` | Locations: field (table) types, creating tables in batches, rooms by name. |
| `standings_pdf/` | Standings downloads and venue signs share the PDF artwork and placement editor. |
| `ical/` | Calendar export links and feeds. |
| `web/` | Page chrome and view helpers: navigation, crumbs, widgets, CRUD bases. |
| `forms/`, `views/`, `templatetags/` | Django forms, views and template tags, one module per area. |

At the top level:

- `models/`: the tournament, league, stage, team and field models, one module
  per concern. Its `__init__.py` also imports the models that live in the
  packages above, so `from core.models import X` works for every `core` model.
- `roles.py`, `scopes.py`, `mixins.py`, `visibility.py`: who may see and do
  what. `roles` is the fixed list of staff roles and capabilities, `scopes`
  the permission predicates, `mixins` the view gates.
- `archive.py`, `concurrency.py`: the tournament row lock and conflict
  detection that every write goes through.
- `audience.py`: who an event or a mail is for; `audience_choices.py` (the
  pick-list choices and preview) and `audience_readers.py` (readers over an
  event's audience) build on it.
- `sports.py`, `league_catalog.py`, `regions.py`: the fixed tables of sports,
  standard leagues and RCJ regions.
- `urls.py`, `tournament_urls.py`, `auth_urls.py`: URL routes.

## Inside `soccer`

The same rule as in `core`.

| Package | What it holds |
|---|---|
| `schedule/` | Placing matches on tables and times (`autoplace`), changing the schedule afterwards, its problems and warnings, ripple shifts, table swaps, lunch. |
| `referees/` | Assigning referees to matches, conflicts of interest and their alerts, experience, past events. |
| `results/` | Actual and counted scores, standings, a stage's final ranking, the award ranking, place overrides, the Ranking page. |
| `publish/` | Publishing matches, the snapshot of a published match, the publish to-do. |
| `stages/` | A league's stage plan and series, what a stage takes from the one before, the stage fixtures page, run state, format suggestions, withdrawals. |
| `calendar/` | Matches on the event calendar (`feed`), moving them there (`mover`, `moves`), and iCal export. |
| `fixtures/` | Generating fixtures: round robin, Swiss, single elimination. |
| `refplan/` | The referee planner and its solver. |
| `catigoal/` | Importing a tournament from Catigoal. |
| `services/` | Writes several pages share: match writes, advancing, auto-seeding, Swiss pairing. |
| `api/` | The token-authenticated referee app API. |
| `models/`, `views/`, `templatetags/` | Django models, views and template tags. |

At the top level: `importance.py` (how important a match is, read by the
schedule and the referee planner), `match_numbers.py`, `permissions.py`
(match-scoped access), `todo.py` and `inspection_gate.py` (what `core` and
`inspection` ask soccer for), `league_provisioning.py` (what a new league
gets from its catalog row), `match_codes.py` (what a league's new code does to
its match codes), `activity_context.py` (the context soccer's audit
entries are written with), `forms.py` (match forms), `modules.py` and
`module_forms.py` (communication modules), and the URL modules.

## Inside `rescue`

| Package | What it holds |
|---|---|
| `rules/` | Scoring as data. A rule set says what earns points, when it counts and how the score is put together. `graph/` (the rule graph: `model` and `fields` read and canonicalize the stored JSON, `catalogue` and `nodes` list the generic math node types (numbers, arithmetic, compare, choose, columns) and the two link types (number, yes/no) with their ports and cardinality, `check` is the live check behind the problem list (it works out which values are columns, one per row of a List, and which may be fractions), `evaluate` is pure: graph + run values -> score and breakdown with exact fractions and columns, `units` parses exact decimals, `summary` words a node's main setting for its face on the canvas, `dryrun` runs sample runs; its `graph_problems` is the whole check (the check, then this dry run), run by the editor on every check, pop-up, Connect to, Save and Try, not only at Save, and by `service` before a run is scored, so rules that fail it score nothing, `changes` words the difference between two graphs; format in `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`), `adapters/` (map and judge payload -> run values, one per league; `binds` ties an input node to what an adapter provides), `service` (a stage's rule set, scoring a run), `rescore`, `preview` (Try it: a stored run scored under an unsaved draft), `models` (the rule set and version rows, the content hash), `library` (the bundled site library and tournament copies), `editor_views` and `editor_forms` (the graph editor page and its pop-up forms) and `views` (a stage's rules and its Rule sets tab, the site library). |

The judge views (`judging_*.py`) only collect the payload and call `rules.service.score_run`.
The old per-league scoring functions are gone. The bundled rule sets are data: the tests only check that
each one loads and dry-runs without an error (`rescue/tests/test_rules_graph_library.py`).

## Conventions

These hold for new code. Some older code does not follow them yet.

- A package's `__init__.py` is empty; import from the module
  (`from core.mail.recipients import ...`). Not yet, for example:
  `core/forms`, `core/setup/setup_templates`, `documents/library`,
  `inspection/library`, `soccer/fixtures`, `soccer/models`,
  `soccer/refplan` and `soccer/services`.
- Imports are absolute.
- A source file is at most 1,000 lines; `scripts/check_file_size.py` checks it
  in CI. The one exception, `static/js/calendar_app.js`, is listed there with
  its reason, and so are the files still waiting to be split.
- Templates are in `templates/<area>/`, static files in `static/`.
- Tests are in `<app>/tests/`; browser tests are in `tests/browser/`.
