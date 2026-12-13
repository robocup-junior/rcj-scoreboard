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
gets from its catalog row), `activity_context.py` (the context soccer's audit
entries are written with), `forms.py` (match forms), `modules.py` and
`module_forms.py` (communication modules), and the URL modules.

## Inside `rescue`

| Package | What it holds |
|---|---|
| `maps/` | Code about the shape of a map, apart from its forms and pages. A map is one document, `rcj-rescue-map` version 1 (`format`: read, validate, canonicalize and export for Line and Maze; Maze walls sit on tile edges with the border implicit; placements are `elements` with the `attrs` the organizer set, never computed ones; unknown types and attributes survive). `RescueMap.definition` stores it; a stored definition that is not that document stands for an empty map of its league and size. `model` is the one accessor layer the judge code reads a document through (Line path and stretches, ordered placements); `rings` is the cognitive-target rule (`rings_state`, `ring_pattern`) with `scripts/gen_rings_fixture.py` writing the fixture of all 3,125 patterns both languages are tested on. `maze_linear` works out which Maze tiles are linear (next to a wall chain joined to the outer wall) and which a robot can reach, from the walls, the start tile and the floor changes; which tiles count as walled on all four sides is the `virtual_wall` flag of the element types in force (`analyse` for a document, `recalculate` for the old editors' cells). A port of the Rescue CMS's `mazeLinear.js` (MIT); `static/js/rescue_maze_linear.js` is the same for the browser. `legacy_editor` is a temporary bridge from a Maze document to the CMS-shaped JSON the old Maze judge screen and the scoresheet PNG speak (`to_editor`); it goes with them at the cutover (a Line map has no such bridge: its judge code reads the document through `model`). `checks` lists a map's Must fix / To do / Note problems against its stage's rule set; `taps` is what the judge taps on it (placed counts, Line stretches, Maze victims with the points each pays). `rescue/views/map_elements.py` draws the builders' palette and cards from the stage's rule set (`rescue_maze_overlay.js` is the Maze overlay). `line_placement` is the Line twin of `maze_placement` (tiles from the tile set, turns, floor changes, elements, the start and restart tiles, the evacuation zone's walls; `rescue/tests/fixtures/line_placement.json` holds the cases it and `static/js/rescue_line_model.js` both answer); `tile_library/palette` turns the site's tile designs into what the Line builder offers and embeds (the tile set, and the notes for attributes the rule set cannot link). |
| `static/js/rescue_map_*.js`, `rescue_line_*.js`, `rescue_cognitive_rings.js` | The map builders in the browser, Maze and Line, one core (no framework, no build step). `rescue_map_model.js` is the JavaScript twin of `maps/format.py` and `maps/maze_placement.py` (the document and the rules of placing; `rescue/tests/fixtures/maze_placement.json` holds the cases both answer); `rescue_map_history.js` one undo stack for every edit; `rescue_map_selection.js` copy, paste, rotate and delete of a block; `rescue_map_marks.js` how a placed element looks; `rescue_map_edges.js` the edge-based grid and the wall tool; `rescue_map_inspector.js` the docked inspector, drawn from the attributes of the element's type; `rescue_map_tools.js` the Wall, Tile, Element and Select tools and the shortcuts; `rescue_map_guide.js` the guide; `rescue_map_builder.js` the page (it takes an environment of element types, a rule-set flag and a locked flag, so another page can build maps with it, and dispatches on its `league`). The Line builder adds, through that environment: `rescue_line_model.js`, the twin of `maps/line_placement.py` (tiles from the tile set, turning, start tiles, floor changes, elements, the evacuation zone's walls; `rescue/tests/fixtures/line_placement.json` holds the cases both answer); `rescue_line_view.js` what a placed tile shows (its design, turned, the marks, the route's numbers), the list of passages and the PNG; `rescue_line_tools.js` the Tile tool's palette and modes; `rescue_line_inspector.js` the panel of a tile; `rescue_line_route.js` the route of the line (the twin of `maps/line_route.py`). `rescue_cognitive_rings.js` is the rings rule (the twin of `maps/rings.py`, tested on `fixtures/rings.json`), the generator and the rings control (CMS code, MIT, credited in its header); `rescue_maze_linear.js` with `rescue_maze_overlay.js` draws linear / floating tiles for the types that declare `computed:tile_kind`. |
| `public/` | The public map builders under `/service/`: no login, no tournament, no rule set, nothing stored on the server. `views.HomeView` lists the Line and Maze builders and links to the Erebus World Editor for Simulation worlds; `BuilderView` is the tournament builders' page body (`templates/rescue/_map_builder.html`, the same editor core) handed `rescue.views.map_elements.public_builder_context`: the site library's types read only (the bundled seeds when the library is empty), every tile design usable, no rule set (`environment.public`). The map lives in the browser: a draft in `localStorage` (`rescue_editor_draft.js`, `keep`), Export and Import as files (`rescue_editor_public.js`), and types the visitor makes in the page (`rescue_editor_newtype.js`) that go into the map's `types`. The four POSTs (`cards`, `check`, `png`, `targets-pdf`) answer for the document they are given through `maps.format` (a body over 1 MB is refused, the pictures are rate limited) and write no row. |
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
