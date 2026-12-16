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
| `documents` | Documents teams hand in, and their review. Its `graphs/` package holds the one scoring graph of each league: `bundled` (the bundled graphs and the library rows), `adopt` (`bind`: a library graph's roles and templates bound to a league's parts, nothing else changed; `add_missing`), `templates` (a site graph's documents named by template uid: the pick list and the notes), `parts` (the league's parts and what the graph's input nodes read), `overall` (the league's graph, its evaluation, totals (`None` while nothing is wired into the Score node), incomplete flags, part problems, weights), `rubric` (a document's or interview's points read from the graph), `library` (site library, `ensure_graph`: a league gets a copy of the library graph of its kind when it is added, else the empty graph, Update from library), `tab`, `views` and `urls` (the Scoring graph tab of the Ranking pages and the site library pages). |
| `rcj_scoreboard` | Django settings and the root URL configuration. |

The sport apps build on `core`. `core` also reaches into the sport apps in
places (the calendar, publishing and the to-do list ask each sport what it
has). That is known and is to be untangled; do not add to it.

## Inside `core`

A module that belongs to one domain lives in that domain's package. A module
that many domains build on sits at the top level.

| Package | What it holds |
|---|---|
| `activity/` | The audit trail: writing entries (`audit`), tagging them, and the Activity page. |
| `calendar/` | The calendar page: where its items come from (one provider per kind), filters, drag and drop, the busy check, table hours. |
| `rule_graph/` | The graph editor and engine shared by Rescue rule sets and the scoring graphs: `model` and `fields` read and canonicalize the stored JSON, `catalogue` and `nodes` list the node types (each with the scopes it may be used in) and the link types, `check` is the live check behind the problem list, `evaluate` is pure (graph + input values -> score with exact fractions; `evaluate_scores` scores all teams of a ranking together), `units`, `summary`, `node_help` (what each node kind does, with worked examples the tests run), `upgrade` (stored graphs from before a node changed), `dryrun` and `changes` support the editor, `editor_views` and `editor_forms` are the editor pages. Format: `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`. |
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
| `rules/` | Scoring as data. A rule set says what earns points, when it counts and how the score is put together. The rule graph itself is `core/rule_graph` (shared with the scoring graphs of `documents/graphs/`), `service` and the `adapters/` below use it. `adapters/` (map and judge payload -> run values, one per league; `binds` ties an input node to what an adapter provides), `service` (a stage's rule set, scoring a run), `rescore`, `preview` (Try it: a stored run scored under an unsaved draft), `models` (the rule set and version rows, the content hash), `library` (the bundled site library and tournament copies), `views` (a stage's rules and its Rule sets tab, the site library). |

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
  (nightly CI only). The one exception, `static/js/calendar_app.js`, is listed there with
  its reason, and so are the files still waiting to be split.
- Templates are in `templates/<area>/`, static files in `static/`.
- Tests are in `<app>/tests/`; browser tests are in `tests/browser/`.
