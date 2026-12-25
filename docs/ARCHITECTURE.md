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
| `documents` | Documents teams hand in, and their review; the files staff hand out (the Cabinet), the team portal, and the scoring graph of each league. |
| `interviews` | Team interviews, shared by soccer and rescue: a league's interviews with their rubric, the interviewers' assignments and scores, the schedule tab, and the template library. It reuses the rubric engine and review form of `documents`. |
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
| `activity/` | The audit trail: writing entries (`audit`), tagging them (`tags`), the filters of the Activity page (`filters`) and its rendered entries (`page`, `record_states`). |
| `calendar/` | The calendar page: where its items come from (one provider per kind), `entries` (one shape for a match or a run), filters, drag and drop, the busy check, table hours, and painting the hours of tables and referees (`painting`). |
| `rule_graph/` | The graph editor and engine shared by Rescue rule sets and the scoring graphs: `model` and `fields` read and canonicalize the stored JSON, `catalogue` and `nodes` list the node types (each with the scopes it may be used in) and the link types, `check` is the live check behind the problem list, `wiring` has every walk along the wires, `port_kinds` the link types a port can still take, `evaluate` is pure (graph + input values -> score with exact fractions; `evaluate_scores` scores all teams of a ranking together), `units`, `summary`, `node_help` (what each node kind does, with worked examples the tests run), `upgrade` (stored graphs from before a node changed), `dryrun` and `changes` support the editor, `editor_views` and `editor_forms` are the editor pages, `library` and `library_views` what the two site libraries of graphs share. The stored format is in `model` (the envelope), `catalogue` (node types and ports) and `fields` (settings). A node type never gets a new meaning; a new meaning is a new type. |
| `team_events/` | Calendar items such as breaks and ceremonies: models, writes, categories, planning, their calendar provider. |
| `teams/` | What belongs to a team: contacts, contact kinds, its schedule, and the CSV import (`csv_import` reads the file, `csv_apply` writes the confirmed preview; the same pair is in `people/` and `soccer/referees/`). |
| `mail/` | Composed mail: models, recipients, saved texts, `sending` (one message to many recipients), views. |
| `notifications/` | Automatic notices and reminders: the rules and their panel (`reminders`, `reminders_describe`, `reminder_reset`, a team's own in `team_reminders`), the `planner` that queues mail, `message` (what a reminder or change notice says), the `outbox` that sends it, `waiting` (what can be done to a message that has not gone out), opt-in, `follow` (visitors who follow a team), and `lookup` ("Why wasn't I notified?"). |
| `publish/` | Working and published values, the publish bar, and publishing a selection of matches and calendar items (`selection`). |
| `setup/` | The setup wizard, creating a tournament (`create`) and its leagues (`league_picker`, `leagues`), the standard setup (`apply_template`), copying and exporting tournaments, the to-do list (`todo`; `todo_items` builds a sport's items, `todo_panel` is the dashboard's card). |
| `people/` | People and their roles: the one path to give and take roles (`service`; `role_tokens` is what the volunteer pages offer and set, `seats` who fills the people a calendar item needs), volunteer applications (`submit` records one from the form or a join link, `wishes` reads the roles asked for, `decisions` makes the decision a page posted), accommodation (`accommodation` the requests, `accommodation_beds` the blocks and counts, `accommodation_decisions` the confirmations), `managers` (whom to tell when the organizers have something to do), join links, CSV import. |
| `referees/` | The calendar by person: a column for everyone who runs something, and how many referees are available. |
| `fields/` | Locations: field (table) types, creating tables in batches, rooms by name. |
| `standings_pdf/` | Standings downloads and venue signs share the PDF artwork and placement editor. |
| `ical/` | Calendar export links and feeds; `items` is what a feed holds. |
| `enquiries/` | Questions to a tournament: the contact form, volunteers' questions, the mailbox read over IMAP, staff replies. |
| `badges/` | Printed badges: badge kinds, other badges, the sheet layout, the PDF. |
| `backups/` | The record of each database backup, its health, and the site admins' backup page. |
| `changelog/` | Reads `CHANGELOG.md` for the What's new page. |
| `web/` | Page chrome and view helpers: `shell` (the sidebar and topbar of every page), `toasts`, `footer`, navigation, crumbs, widgets, the bases of row and list pages (`crud`) and of the organizers' pages with a `?sport=` (`sport_pages`), the import pages (`csv_import`), the actions of site library pages (`library_views`), shared downloads (`responses`). |
| `forms/`, `views/`, `templatetags/` | Django forms, views and template tags, one module per area. |

At the top level:

- `models/`: the tournament, league, stage, team and field models, one module
  per concern; `guards.py` keeps a row's links inside its tournament. Its `__init__.py` also imports the models that live in the
  packages above, so `from core.models import X` works for every `core` model.
- `roles.py`, `scopes.py`, `mixins.py`, `visibility.py`: who may see and do
  what. `roles` is the fixed list of staff roles and capabilities, `scopes`
  the permission predicates, `mixins` the view gates.
- `archive.py`, `concurrency.py`: the tournament row lock and conflict
  detection that every write goes through.
- `audience.py`: who an event or a mail is for, as an `Audience` object: its
  stored JSON, the values of the pick list, the people it reaches.
  `audience_choices.py` has the pick-list choices and the preview.
- `library.py`: the site libraries and the copies tournaments make of them. An
  app has one `LIBRARY` for each of its libraries. `names.py` finds the free
  name of a new or copied row.
- `seeded.py`: the lists every tournament starts with and then edits (contact
  kinds, badge kinds, calendar item categories, field types).
- `importing.py`: reading a CSV or JSON file, the rows of a preview, and writing
  a confirmed one.
- `sports.py`, `league_catalog.py`, `regions.py`: the fixed tables of sports,
  standard leagues and RCJ regions. `affiliation.py` cleans and compares the
  organizations and regions of a team or referee.
- `sign_in.py`, `site_address.py`, `shorturl.py`, `ratelimit.py`, `health.py`,
  `logging_filters.py`: the sign-in redirect, the address used in links built
  outside a request, short links, rate-limit keys, the health probe and
  metrics, and removing tokens from the logs.
- `richtext.py`, `csv_safe.py`, `pdf_text.py`, `numbering.py`, `ids.py`,
  `text.py`: safe HTML, safe CSV cells, PDF text, natural name order, ids that
  arrive as text, counts and lists of names in sentences.
- `storage.py`, `artwork_files.py`: cleaning up stored files, and the artwork of
  badges and standings.
- `management/demo.py`: the base of the commands that write demo data.
- `urls.py`, `tournament_urls.py`, `auth_urls.py`, `onstage_urls.py`: URL routes.

## Inside `soccer`

The same rule as in `core`.

| Package | What it holds |
|---|---|
| `schedule/` | Placing matches on tables and times (`autoplace`), changing the schedule afterwards, the check of a proposed place (`slot_checks`), its problems and warnings, ripple shifts, table swaps, lunch. Which setting wins when a value is set in several places: [defaults-precedence.md](defaults-precedence.md). |
| `referees/` | Assigning referees to matches, conflicts of interest and their alerts, `eligibility` (which matches a referee keeps when their terms change), experience, past events, a referee's schedule, and the CSV import (`windows` reads the hours in a file, `affiliation_import` finds the conflicts new organizations cause). |
| `results/` | Actual and counted scores, standings, a stage's final ranking, the award ranking, place overrides, the Ranking page. |
| `publish/` | Publishing matches, the snapshot of a published match. |
| `stages/` | A league's stages as one plan (`series`), what each stage's fixtures look like (`summary`), what a stage takes from the one before, the stage fixtures page, run state, format suggestions, withdrawals. |
| `calendar/` | Matches on the event calendar (`feed`), moving them there (`mover`, `moves`), and `entries` (matches as teams, the public and calendar feeds see them). |
| `fixtures/` | Generating fixtures: `generate` reviews and writes them, with a planner per stage type (round robin, Swiss, single elimination); `rounds` names the rounds of a knockout, `resolve` puts results into the matches that wait for them, `common` has the refusals and the stage lock. |
| `refplan/` | The referee planner and its solver. |
| `catigoal/` | Importing a tournament from CatiGoal; `service` reads the feed, previews the plan and runs it. |
| `services/` | Writes several pages share: saving a result (`match_writes`; `result_requests` reads a submitted one), reopening, advancing, auto-seeding, Swiss pairing. |
| `api/` | The token-authenticated referee app API; its contract with the app is [referee-api.md](referee-api.md). |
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
| `maps/` | The shape of a map, apart from its forms and pages. A map is one JSON document (`format`, version 2, for Line and Maze) that embeds the element types and tile designs it uses, so scoring reads the map's own copies and never the library. The other modules know its tiles, edges and walls (`grid`), walk its route, work out the evacuation zone, check it and print it; `model` is what the judge code reads it through, and `tile_library/` holds the Line tile designs of the site and of each stage. Each module's docstring has its rules. |
| `static/js/rescue_editor_*.js`, `rescue_map_history.js`, `rescue_cognitive_rings.js` | The map builders in the browser: Maze, Line and the public ones share one core with no framework and no build step. `rescue_editor_builder.js` wires it to a page and lists the files it needs; each file's header says what it does. Placing things (`_place`, `_line`) is browser code only; the server validates the result. `_doc`, `_route` and `rescue_maze_overlay.js` are twins of `maps/format`, `line_route` with `line_zone`, and `maze_linear`: change both sides together. The fixtures in `rescue/tests/fixtures/` test all of them. `rescue_tile_*.js` is the tile editor, `rescue_element_form.js` the element type form. |
| `public/` | The public map builders under `/service/`: no login, no tournament, no rule set, nothing stored on the server. The page is the tournament builders' page body with the site library's element types; the map stays in the visitor's browser and in the files they export. The POST routes answer for the document they are given and write no row. |
| `rules/` | Scoring as data. A rule set says what earns points, when it counts and how the score is put together. The rule graph itself is `core/rule_graph` (shared with the scoring graphs of `documents/graphs/`), `service` and the `adapters/` below use it. `adapters/` (map and judge payload -> run values, one per league; `binds` ties an input node to what an adapter provides), `layout/` (the judge-screen layout: how each input is entered and what the controls do; `starter` works one out from the graph for a rule set that stores none, `check` lists what is wrong or missing in one), `service` (a stage's rule set, scoring a run), `rescore`, `preview` (Try it: a stored run scored under an unsaved draft), `models` (the rule set and version rows, and `version_hash`, over the graph and the scoring part of a stored layout), `library` (the bundled site library and tournament copies), `views` (a stage's rules page, the site library). |
| `elements/` | Element types of the map builders: the schema, the bundled types, the site library and a stage's copies (`library`), their form and icons. |
| `judge/` | The judge screens (`views`, `simulation`), the judge log and what follows from it: what the controls of the layout do to the entries (`controls`), the rows a map gives a judge, the run values for a rule graph, the maximum score of a map. |
| `views/`, `templatetags/` | Django views and template tags. `views/base.py` has the bases of the pages of one stage and of one map. |

At the top level: `run_page.py` and
`run_writes.py` (one run's page, and the guards every write to a run shares),
`schedule_generator.py`, `schedule_plan.py` and `schedule_fit.py` (generating
runs, the preview, and what the calendar allows), `calendar_feed.py` and
`calendar_moves.py` (runs on the calendar and moving them), `ranking.py`,
`ranking_stages.py`, `ranking_overall.py`, `ranking_page.py` and
`place_overrides.py` (rankings), `publishing.py` (what the public sees),
`map_render.py` (a map as an image), `stage_library.py` (a site library whose
copies belong to stages: element types and tiles),
`league_provisioning.py` (the stages a new league gets), `todo.py` and
`inspection_gate.py` (what `core` and `inspection` ask rescue for),
and `models.py`, `forms.py`,
`constants.py` and `urls.py`.

The judge views (`judge/views.py`, `judge/simulation.py`) only collect the payload and call `rules.service.score_run`.
The bundled rule sets are data: the tests only check that
each one loads and dry-runs without an error (`rescue/tests/test_rules_graph_library.py`).

## Inside `documents`, `inspection` and `interviews`

Most modules of these three sit at the top level of the app, one per page or
job. The same names mean the same thing in each: `hub.py` is the organizers'
main page, `nav.py` its tab bar and `todo.py` its to-do items. The site library
of each (`core.library`) is `documents/library/`, `inspection/library/` and
`interviews/templates_lib.py`; the first two also hold the bundled files.

In `inspection`, `checklists.py` manages the checklists, `points.py` a league's
inspection points, `recording.py` writes a recorded inspection and `record.py`
reads one back, `occasions.py` is what each sport says about its matches or runs,
`team_notes.py` reviews the comments of referees and judges, and `team_views.py`
with `photo_views.py` is the team page.

`documents/graphs/` holds the one scoring graph of each league:

- `bundled`, `library`, `adopt`, `templates`: the bundled graphs, the site
  library, binding a library graph to a league's parts, and naming a document
  by its template.
- `parts`, `overall`, `rubric`: what the graph's input nodes read, the league's
  totals, and the points of one document or interview. A total is `None` while
  nothing is wired into the Score node, never 0.
- `choices`, `tab`, `views`, `urls`: the editor's pick lists, the Scoring graph
  tab of the Ranking pages, and the site library pages.

`interviews` reuses the rubric engine and the score form of `documents`:
`documents/models/judging.py` (the abstract rubric and score sheet) and
`documents/sheet_views.py` (the judge's form, save, submit, conflict and reopen
request) serve both. `documents/review_overview.py` is the organizers' view of a
team's reviews.

## Browser scripts

`static/js/rcj.js` loads in the head of every page and holds what the others
share: elements, server calls, dialogs, toasts, swapping part of a page.
`page_behaviours.js` has the small behaviours a template turns on with a `data-`
attribute (ask first, submit on change, reveal, copy a link); there is no script
tag to add for them.

## Conventions

These hold for new code. Some older code does not follow them yet.

- A package's `__init__.py` is empty; import from the module
  (`from core.mail.recipients import ...`). Not yet, for example:
  `core/forms`, `core/models`, `documents/library`, `documents/models`,
  `inspection/library` and `soccer/models`.
- Imports are absolute.
- A source file is at most 1,000 lines; `scripts/check_file_size.py` checks it
  (nightly CI only). An exception would be listed there with its reason (there is none now),
  and so are the files still waiting to be split.
- Templates are in `templates/<area>/`, static files in `static/`.
- Tests are in `<app>/tests/`; browser tests are in `tests/browser/`.
