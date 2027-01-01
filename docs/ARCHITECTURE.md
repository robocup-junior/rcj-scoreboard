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
| `regional` | Prototype: founding a regional committee and its elections. A region with its founders (`founding`, `access`), each account's one profile (`profiles`), institutions, the several accounts that act for each and stand-in teams (`institutions`), invitations by e-mail to a board seat or to act for an institution (`invitations`: five a day for each person, a hashed token in the link, accepted only by the account of the invited address), the board and its terms (`board`), who has a vote and who may stand (`electorate`, which asks the election rules), the election rules (`rules/`: each of the five rules is a graph of `core/rule_graph` kept in the bylaws; `defaults` the default graphs, `facts` the facts about a person read from the region at one place, `evaluation` the answer and its reasons as sentences, `sentences` a rule as a sentence, `federation` what the Federation requires of the rules), the bylaws settings and text (`bylaws/`), endorsements of candidates and the order they are listed in (`endorsements`), and the votes (`ballot/`: `service` calls votes, fixes the voters at opening, keeps the roll and the ballot box and counts; `ristretto` and `lsag` are the ring signature of a secret ballot, `open_vote` a vote cast in the open, `tally` the arithmetic). A site admin adds a region that already has a committee (`existing`: accredited from the start, no founders, check or application, its chair invited by e-mail). Everything but secret ballots is in the audit log as site entries that name their region and institution (`models/audit.py` says what is logged, masked and never logged: `Ballot` and `KeyCopy` never are); `log/` reads it for the log of a region and the log of an institution, each entry as a sentence, and says who reads which.
 It reads nothing from a tournament and no other app imports it; the home page and the side menu show its "Getting started" and "Your regions" through the template tags of `regional/templatetags/regional_nav.py`. |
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
| `dashboard/` | The staff dashboard's timeline: progress rings, the day, weeks or final digest, podiums and "Needs you". |
| `rule_graph/` | The graph editor and engine shared by Rescue rule sets, the scoring graphs and the election rules of a region: `model` and `fields` read and canonicalize the stored JSON, `catalogue` and `nodes` list the node types (each with the scopes it may be used in) and the link types, `check` is the live check behind the problem list, `evaluate` is pure (graph + input values -> score with exact fractions; `evaluate_scores` scores all teams of a ranking together), `units`, `summary`, `node_help` (what each node kind does, with worked examples the tests run), `upgrade` (stored graphs from before a node changed), `dryrun` and `changes` support the editor, `editor_views` and `editor_forms` are the editor pages. Format: `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`. |
| `team_events/` | Calendar items such as breaks and ceremonies: models, writes, categories, planning, their calendar provider. |
| `teams/` | What belongs to a team: contacts, contact kinds, CSV import, its schedule. |
| `mail/` | Composed mail: models, recipients, saved texts, views. |
| `notifications/` | Automatic notices and reminders: rules, planner, outbox, opt-in. |
| `publish/` | Working and published values, the publish bar and the publish pop-up. |
| `setup/` | The setup wizard, setup templates, copying and exporting tournaments, the to-do list. |
| `people/` | People and their roles: the one path to give and take roles, volunteer applications, join links, CSV import. |
| `referees/` | Referee import, the referee calendar, a referee's schedule. |
| `fields/` | Locations: field (table) types, creating tables in batches, rooms by name. |
| `standings_pdf/` | Standings downloads and venue signs share the PDF artwork and placement editor. |
| `ical/` | Calendar export links and feeds. |
| `i18n/` | Languages: which pages are translated, the language a visitor chose, the translation files and the check that finds unmarked texts. How to translate: `docs/TRANSLATING.md`. |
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
| `services/` | Writes several pages share: match writes, advancing, auto-seeding, Swiss pairing. Live scores too: `live_events` (what the phones send), `live_feed` (what the game controllers send, and its confirmation by an organizer), `live_timeline` (the goals and periods of a match on its page), `live_push` (what the public may see of it), `live_socket` (the pages' WebSocket). |
| `api/` | The token-authenticated APIs: the referee app's, over HTTP and WebSocket, and the game controllers' (`/api/v1/live/`). |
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
| `maps/` | Code about the shape of a map, apart from its forms and pages. A map is one document, `rcj-rescue-map` **version 2** (`format`: read, validate, canonicalize and export for Line and Maze; a version 1 file is refused with "redraw it"). It holds the size, `holes` (tiles taken out; the border is implicit and follows them), `walls` on tile edges, the **embedded element `types`** the map uses (the map's own copies: they, not the library, decide what an element scores or does), `elements` (a type, a tile, a wall or corner for wall and corner placements, and the `attrs` the organizer set, never computed ones; the built-in `floor_change`, whose partner on the target floor is derived in `floors`; a Maze map has no `start` field: its start is an element of a type with the **role** `start` (a registry like the effects, `elements/schema.ROLES`; `schema.role_tiles` reads it, `checks` say when there is none or two)), and, for Line, `tiles` (a design, a rotation in 90 degree steps, a mirror) with the `designs` embedded in `tile_set` (shapes, edge points, per-tile rule-set links) and a `route` worked out on every read. There is no time field (a run's limit is the rule graph's Time input) and no CMS shape. `RescueMap.definition` stores it; a stored definition that is not a document stands for an empty map. `line_route` walks the line along the designs' edge points from the start tile, lists every passage in order and ends at the end tile, at the zone's entrance or where the line is left; a tile design has a **role** (normal, start, end; start and end have exactly one connection) and the route, zone and checks read it, never a name or a picture; the evacuation zone's entrance and exit are not tiles but elements of types with the `zone_entrance` and `zone_exit` **effects** placed on a tile edge (D101; each effect declares the leagues and placements it is valid for in `elements/schema.EFFECT_SCOPE`): `line_zone` works out the zone (a flood from the tile across the entrance's edge, stopped by walls, holes and the two gap edges; both markers sit on the tile before the zone, D105; no entrance means no zone; a zone that floods onto the start, the route or a marker tile is not closed), and the route restarts on the exit's tile; a map's `league_type` (standard or entry, both leagues) makes an Entry route end at the zone (D104). `maze_linear` (a port of the Rescue CMS `mazeLinear.js`, MIT) reads the `no_entry` effect and the `start` role of the embedded types and follows floor changes. `maze_placement`, `line_placement` hold the rules of placing (the browser has twins; `rescue/tests/fixtures/` holds the cases both answer); `checks` and `path_checks` give the Must fix / To do / Note problems (with the tiles to highlight), `course_check` the tiles a map's on-field check covers and the ticks saved on the map (the only way a map becomes Ready, D95; any edit of the definition clears both in `RescueMap.save`), `taps` the left card, `targets_pdf` the PDF writer and the PDF of cognitive targets, `rings` the ring rule and generator, `model` the one accessor layer the judge code reads a document through, `legacy_editor` the bridge the old judge screens use until the cutover, `tile_library/` the site Line tile library (shape-based designs, edge points, links, the marker snap; `library` loads the bundled tiles by their stable `id` and `version`, never by name, and keeps a tile an admin edited; `stage_tiles` and `stage_views` a Line stage's own copies of the library, the Tile set tab of the map builder: each stage copies the tiles labelled with its default rule set's name when it is made, filters them by label, and a rule change makes links to inputs the rules lack none; `tile_set_pdf` prints the tiles shown as a PDF in one of three formats: an A4 overview at 1:2 to 1:30, full size on 30 × 30 cm pages, or full size on borderless A3 with cut marks and a ruler; it also gives the export dialog its page counts, file names and page geometry) |
| `static/js/rescue_editor_*.js`, `rescue_map_history.js`, `rescue_cognitive_rings.js` | The map builders in the browser, Maze, Line and the public ones: one core, no framework, no build step, taking an `environment` (types, rule set or none, tile set mode, public). `rescue_editor_doc.js` is the twin of `maps/format.py`, `_place.js` and `_route.js` those of the placing rules and of `line_route` / `line_zone`; `_core`, `_view`, `_draw`, `_tools`, `_selection`, `_keys` and `_checks` are the editor (hand, zoom, pan, fit, wall line, eraser, shape, region select, hover outline, Fix and Fix all, guide); `_inspector` draws the panels of an element, a tile and a block from the types' fields, `_cards` shows them as draggable info cards beside what was clicked, `_palette` lists every element type available to the map (the library's too, embedded when first armed); `_draft` keeps the draft in the browser; `_public` and `_newtype` are the public builder's parts. `rescue_tile_*.js` is the tile editor and the tile library's bulk bar, `rescue_element_form.js` the element type form. Shared fixtures in `rescue/tests/fixtures/` prove each twin |
| `public/` | The public map builders under `/service/`: no login, no tournament, no rule set, nothing stored on the server. `views.HomeView` lists the Line and Maze builders and links to the Erebus World Editor for Simulation worlds; `BuilderView` is the tournament builders' page body (`templates/rescue/_map_builder.html`, the same editor core) handed `rescue.views.map_elements.public_builder_context`: the site library's types read only (the bundled seeds when the library is empty), every tile design usable, no rule set (`environment.public`). The map lives in the browser: a draft in `localStorage` (`rescue_editor_draft.js`, `keep`), Export and Import as files (`rescue_editor_public.js`), and types the visitor makes in the page (`rescue_editor_newtype.js`) that go into the map's `types`. The four POSTs (`cards`, `check`, `png`, `targets-pdf`) answer for the document they are given through `maps.format` (a body over 1 MB is refused, the pictures are rate limited) and write no row. |
| `rules/` | Scoring as data. A rule set says what earns points, when it counts and how the score is put together. The rule graph itself is `core/rule_graph` (shared with the scoring graphs of `documents/graphs/`), `service` and the `adapters/` below use it. `adapters/` (map and judge payload -> run values, one per league; `binds` ties an input node to what an adapter provides), `service` (a stage's rule set, scoring a run), `rescore`, `preview` (Try it: a stored run scored under an unsaved draft), `models` (the rule set and version rows, the content hash), `library` (the bundled site library and tournament copies), `views` (a stage's rules page, the site library). |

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
  (nightly CI only). An exception would be listed there with its reason (there is none now),
  and so are the files still waiting to be split.
- Templates are in `templates/<area>/`, static files in `static/`.
- Tests are in `<app>/tests/`; browser tests are in `tests/browser/`.
