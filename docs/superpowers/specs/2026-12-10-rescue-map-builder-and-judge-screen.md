# Rescue judge screen, map builder, element types and public map designers (design)

Design only. Builds on the rule graph of #595 (`feat/rescue-rules-graph`: [graph design](2026-12-05-rescue-rule-graph-design.md), [format v4](2026-12-05-rescue-rule-graph-format.md), [math nodes](2026-12-08-rescue-rule-graph-math-nodes.md)). Plan: [../plans/2026-12-10-rescue-map-builder-and-judge-screen.md](../plans/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes (outside the repo): `project-map/judge-screen-prototype/index.html`, screenshots in its `shots/` folder, the two UX reviews in `critique-judge-flow.md` and `critique-builder-designer.md`, research notes in `erebus-notes.md`, the organizer's answers in `round2-brief.md`.

**Status.** Round 1 was written while the organizer was away (decisions marked as calls). Round 2 (this version) folds in the organizer's answers to the ten open questions and four new directions: computed linear/floating maze tiles, configurable element types, a designer built as fixed pages with a live preview and an in-place editor, and public map designers including the Simulation (Erebus) world editor. Decisions are D1, D2, …; what is still open is under "Open questions". The rules quoted are the Rescue Line 2026 rules (`line2026.pdf`, last updated 2026-03-29).

## Intent

The rule graph says *what* is scored. It deliberately says nothing about *where* a judge enters it. #595 left that to "a later map builder / judge-screen designer": today's three judge screens (`judge_line.html`, `judge_maze.html`, `judge_simulation.html`) are hand-written per league and bound to the graph by adapter names (`binds`: `line.items.gap`, `maze.victims`, …) that live in code. A new input, or a duplicated one, scores its default for ever, because nothing can fill it.

This design makes the judge screen **data**:

- **Judge screen tab** on the rule set (next to *Graph*). It is the only place that decides per-input things. Three sections: **Pages** (the three fixed pages of the judge's screen with a live preview and an in-place editor), **Elements** (the element types: what can be placed on a map and which input each one feeds) and **Templates** (layouts shipped by the committee and your own).
- **Map builder.** On a map the organizer places elements from those types and draws the geometry. It decides nothing about inputs. For Maze, linear and floating tiles are computed from the walls.
- **The judge's flow** these produce: run list → start screen → scoring screen → summary with signatures.
- **Public map designers** (`/service/`): the Line and Maze builders without a tournament, and the Simulation world designer (the Erebus World Editor), reachable without login, as the old Rescue CMS offered them.

## Goals

- A judge on a tablet scores a whole run (Line, Maze, Simulation) from the screen the organizer designed, with every graph input fillable.
- The organizer sees what is not yet placed on any page as one to-do list.
- The number the captain signs is the number the server calculated from the same rules the tablet used.
- A misclick is always one tap from undone.
- The bundled Line 2026, Maze 2026 and Simulation 2026 come with a ready layout and element types, so a new stage works the day it is made.
- A rule change applies to every run of the stage, played ones included, and each run keeps the history of its score.

## Non-goals

- Free-form screen design (colours, arbitrary positions, own widgets). The designer edits what the pages show; the app draws them.
- Changing the rule graph editor, except the two input additions in "Proposed changes to the bundled graphs".
- Soccer, Technical Challenge (keeps its own form).
- A native app. The judge screen stays a web page that can be installed to the home screen.

## Anti-goals (a failure even if it technically works)

- A judge who cannot tell whether the tablet saved their work, or who loses a run's input because wifi dropped.
- A signed number the server does not stand behind.
- A screen setting that changes a score. Layout settings never change points; only what the judge enters and the rules do.
- A rule change that silently leaves some runs on the old rules.
- A designer so open that an organizer can build a screen that cannot score.
- Linear / floating tiles that depend on somebody remembering to tick a box.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **1. Keep per-league screens, only add inputs by hand** | Cheapest, but every new rule set needs code; duplicated inputs stay dead | Rejected: it is the problem |
| **2. One generic "form from the graph"** | Zero design work, but a judge with a robot running cannot use a form of 30 inputs | Kept as the **fallback**: an input on no page shows under "Other inputs" at the end of the Scoring panel, flagged |
| **3. Judge screen tab + element types + map builder + fixed frame (chosen)** | One place decides; some build effort | **Chosen** |
| 4. Fully free layout editor | Most flexible; judges get a different screen per tournament, untestable | Rejected |
| 5. (Round 1) two tools that both decide per-input things | The review showed two "done" states that disagreed | Replaced by 3 on the organizer's decision |

## Vocabulary

| Term | Meaning |
|---|---|
| **Input** | An input node of the rule graph (`tick`, `ticks`, `count`, `capped`, `time`, `list`). What the judge records. |
| **Element type** | A kind of thing that can be placed on a map: Ramp, Checkpoint, PHI victim, Blue tile, Black tile. Defined in the Judge screen tab. **Scored** types feed an input and assign its values; **not scored** types are display and geometry (Black tile, Start tile, Exit, Wall). |
| **Element** | One placement of an element type on a map. |
| **Page** | One of three fixed pages of the judge's screen: Start, Scoring, Summary and signing. |
| **Round** | Inside the Scoring page, the sequence of one stretch (Line): its lack of progress and whether its checkpoint was reached. |
| **Layout** | The document with the element types, the pages' settings and where each input appears. Stored with the rule set version. |
| **Template** | A layout the app ships (committee) or somebody saved. |

On screen the organizer never sees "link", "mode", "row source": one question per input, **"How does the judge enter it?"** (taps it on the map as *this element type*, or enters it in the panel).

## Decisions

Round 1 decisions are kept unless marked "changed" or "replaced".

| # | Decision | Why |
|---|---|---|
| D1 | Element types, page settings and input placement are one **layout** document stored on the rule set version next to the graph, never inside the graph | #595: the graph holds rules only |
| D2 | `binds` is replaced by the layout. The bundled graphs keep `binds` only as the starter-layout generator, then it is removed | One mechanism |
| D3 | **Changed.** Element *types* are rule-set data (they carry input roles); element *placements* are map data. Built-in kinds keep their CMS-compatible tile fields (a ramp is `tile.items.rampPoints`), types the organizer adds are stored in `definition.elements[]` | Maps stay importable and exportable; all maps of a stage behave the same |
| D4 | How the judge enters an input, by type: `ticks` on the map (an element type) or in the panel (a checklist); `tick` in the panel (or a marker element); `count`, `capped`, `time` in the panel only. Decided **only** in the Judge screen tab | Organizer decision 1 |
| D5 | A `list` input has one row source and a source per field (from the map / entered by the judge); Elements assigns the map-side values (victim kinds), Pages the judge-side fields | Line stretches and Maze victims need exactly this |
| D6 | **Changed.** The flow frame is fixed: run list → **Start** page → **Scoring** page → **Summary and signing** page. The designer edits what each page shows, never removes a page | Every judge learns one flow; signing cannot be removed |
| D7 | Scoring page: map + side panel (Simulation: panel only). Landscape tablet: map left, panel right 380 px. Portrait tablet: map on top and fixed, the panel scrolls under it. Phone: the panel first, the map under it as an overview | Judges use tablets |
| D8 | **Changed (organizer 10).** Elements that can be tapped on the map are **not repeated in a side list**. The panel holds only what cannot be tapped on the map. On a phone the tiles are too small to hold chips: tapping a tile opens a bottom sheet with that tile's elements (a sheet, not a standing list). Blue-tile visits keep a − / + stepper on the selected-tile card because a count cannot be un-tapped | The map is the input; no double controls |
| D9 | **Changed (organizer 2, 3).** One run clock for the run's slot. **The judge starts it; pressing Start opens a confirm pop-up ("Once started it cannot be paused or reset").** After that there is no Pause and no Reset; it runs to the limit or until the judge presses End of game (the game ends and the game time is recorded: rule 5.7; it is not a pause). The start screen shows the scheduled time and how late it is; a start-time correction needs a reason and is logged. **The limit is the rule graph's Time input `limit`**: the screens read it, no screen sets it. Auto-start at the scheduled time is a later setting | Rules decide the time; a reset could wipe a running run |
| D10 | Undo is an event log: every change is an event with a sequence number; the Undo button names the last one; History lists the saved events | Undo is also the audit trail and the sync unit |
| D11 | Local first: every change is written to the tablet at once and sent in the background; the header says where it is saved (six states) | Flaky wifi must not cost a run |
| D12 | The browser pre-calculates with a JavaScript port of the graph evaluator, proved equal to the Python one by shared fixtures; **the browser uses the same graph version as the server** (the bundle carries it) | The judge sees a number offline |
| D13 | Both **judge and captain draw a signature** (organizer 4). Both → `Signed`. Judge only → `Scored`. The captain's step is a full-screen view, no default choice; a change after the captain signed clears the captain's signature | Rule 8.1.3 |
| D14 | **Replaced.** A run no longer pins a rule version for scoring: it stores what the judge entered, and its score is always the current rules' result. The rule version a run was last scored with is stored as it is today (`rule_version`) | Organizer 8 |
| D15 | Maps with judged runs stay locked (geometry and elements). Duplicate the map to change it | Same rule as today |
| D16 | **Replaced (organizer A).** Linear and floating tiles are **computed**, never set by hand (see "Maze: linear and floating tiles") | Same as the old CMS; fewer wrong answers |
| D17 | Judge-mode styling: 16 px text, 48 px targets with 56 px for the main controls, a darker orange for filled orange (`#c24814`, 5.0:1 with white) until #596 changes `--accent` | #596 |
| D18 | Checkpoint not reached does not end the run: *Robot moved on* / *The run ended here* (only the second closes later stretches). No designer setting for it | Rule 5.5.5 |
| D19 | The evacuation zone is part of the last stretch's round: that round also shows the victims and the exit; lack of progress there lowers the multiplier by 0.05 each | Rule 5.6.8 |
| D20 | End of game is the primary button while the game runs; Check and sign becomes primary after it | Avoid an early finish |
| D21 | **Replaced (organizer 6, correction).** The server's number is the official one and is shown to the judge **before** anyone signs (see "The signed number and the server's number") | A signature on a number nobody stands behind is worthless |
| D22 | **Replaced (organizer 1).** One tool decides: the rule set's **Judge screen** tab. The map builder only places elements and draws geometry; it has no inputs list, no links, no modes | One "done" state |
| D23 | Plain wording on screen: no `tick`, link, mode, row source | Organizers think in what the judge does |
| D24 | **Replaced (organizer 8, correction).** A rule change re-scores every run of the stage with the new rules, played and signed ones too; **the re-scored value is the official score of every run, rankings included**. The score at signing is kept only as an audit trail on the run | A clarification applies to everybody |
| D25 | **New (organizer B).** Element types are configurable in the Judge screen tab (Elements): scored types take their role from a graph input and assign its values; not-scored types carry flags | Victim kinds with their values; black tiles |
| D26 | **New (organizer C).** The designer is the three fixed pages, each a live preview with an in-place editor: click an element, a pop-up shows what can be set | Edit what you see |
| D27 | **New (organizer 9).** Layout templates: the app ships templates from the committee, everybody can make their own | Starting point without lock-in |
| D28 | **New (organizer 5).** "Not correct" on the start screen **blocks** the run until it is fixed (inspection, team name, robot photo, team photo). The head judge can continue with a reason, logged | The wrong robot must not be scored |
| D29 | **New (organizer D).** Public map designers at `/service/` (Line, Maze, Simulation worlds), no login, nothing stored on our server; the same builders inside a tournament save into the stage | The old CMS offered it; the committee wants it back |

## Proposed changes to the bundled graphs

Both are small and were checked: with them the Line 2026 graph passes the graph check (only the note that a new input has no entry) and the Python and the JavaScript evaluators give the same score on a sample run.

1. **Checkpoint reached.** Add a `tick` field `reached` ("Checkpoint reached") to the list input *Stretches between checkpoints* (`in_stretches`), and insert one **If** node: `t_stretch.points → If(then)`, `If(else) ← Number 0`, `If(condition) ← in_stretches.reached`, `If → t_stretch.out` (the Sum). The If lifts over the column like every other node. A stretch then pays its tiles × points per try only when its checkpoint was reached; today every stretch pays whether the robot reached its checkpoint or not. The last stretch (`list1`) has no checkpoint and needs no field. 3 new nodes, 4 links changed or added.
2. **Showed up.** Add a `tick` input "Showed up" and replace the constant `fx_5` (5) into `sum_raw` with `If(showed up, 5, 0)`. Placed on the Start page: advancing sets it to yes.

Both are rule-set changes, so saving them re-scores the stage (D24); the layout carries a `legacy` value per added input ("for runs judged before this input existed: yes") so a re-score does not zero stretches.

**The run limit is a rule-set question, not a screen setting** (organizer 2): the bundled Line and Maze graphs say `limit: 300` for the Time input while the 2026 rules say 8 minutes (480 s); Simulation says 600. If 480 is right it is a change of those two graphs (Open question 4), not of the judge screen.

## Maze: linear and floating tiles (computed)

**Source.** The old Rescue CMS (robocup-junior/rcj-rescue-cms, MIT) computes them in `public/javascripts/admin/mapEditor/mazeLinear.js` (289 lines, one `recalculate(state)` function, shared by its 2026 and 2026E editors), with tests in `test/mazeLinear.test.js`. The CMS scored victims with `mapTiles[coord].isLinear ? 5 : 15` (letter victims) and `? 10 : 30` (cognitive). This repo's maze editor draws walls and black tiles and checks reachability (`rescue_maze_map_editor.js`) but never computes `isLinear`; its judge screen asks the judge for a "linear" tick per tile. That tick goes away.

**The rule, as the CMS code states it.** Cells live on a lattice: tiles at odd x and y, wall cells at even ones. A wall cell and the walls it touches form chains. A **black tile and the start tile count as walled on all four sides** ("virtual walls"). Starting from the start tile's four neighbours and its eight diagonal wall positions, the algorithm follows every wall (real or virtual) that joins the walls reached before, and marks as **linear** the tiles on both sides of every wall of the chain. A wall that never joins the outer wall chain stays out of it, so tiles next to it are **floating**. A stairs/ramp tile that changes floor ignores the wall at its edge (`changeFloorTo`) and continues on the other floor. The same pass sets `reachable` for each tile (a flood from the start through openings). Nothing is computed until a start tile is set. Tiles along the outer wall are linear; the middle of an open field is floating.

**Design.**
- `rescue/maze_linear.py` (a port, with the CMS tests ported and credited, MIT notice kept) is authoritative: it runs when a maze map is saved and stores `isLinear` per tile in `definition.cells` as the CMS did (so CMS import/export keep working). The server recomputes on save and ignores a client-sent `isLinear`.
- The browser builder uses the same algorithm (the CMS file, adapted, in `static/js/`) for the live overlay, with a parity test: the JavaScript and Python versions give the same result on the ported fixtures.
- The judge screen shows `Linear tile` / `Floating tile` read-only on the selected tile and the victim's points (`5 on a linear tile, 15 on a floating one`). The maze adapter fills the victims list's *Tile type* field from the computed value. `is_linear` leaves the judge log.
- Builder: floating tiles hatched, the word in the tile corner, counts ("18 linear · 9 floating · 1 black"), a Must fix check "Unreachable from the start", and "No start tile: linear / floating cannot be computed yet". Prototype: `map-builder-maze.html`.
- Existing maps need no migration (no production data): saving a map computes it.

## A. Map builder

The existing editors get a second mode: **Geometry | Elements**. Geometry is today's tile tools (Line tiles, floors, start, checkpoints; Maze walls, black, blue and red tiles, start, exit, floor transitions). Elements places element types. Screens: `map-builder-line.html`, `map-builder-maze.html`.

- **Palette** (generated from the element types; read only here, with the line "Element types are set in the rule set's Judge screen tab → Elements"). Click a type, then a tile (or tile edge) to add or remove one; arrow keys and Enter place from the keyboard; the tile inspector has "Add element ▾". Types that come from the tile graphics (Line gap, intersection, seesaw) are not in the palette; one line says where they come from.
- **Left card**: "What the judge taps on this map": element type and placed count, read only. Line: the stretches. Maze: the victim rows, with the points each pays by computed tile type.
- **Checks** (Must fix / To do / Note; folded passes; each a button): Maze unreachable tiles, no start tile; Line live/dead victim counts; "Judge screen: 2 inputs are not set up yet → open the Judge screen tab" as the only rules-related line.
- **Locked map**: alert with **Duplicate map**; placing disabled; `Save map` disabled.
- **States**: no maps, an element type's input removed from the rules, a save conflict.
- **Tablet and phone**: a desktop tool; at tablet width it stacks; at phone width it shows the checks only.

## B. Judge screen tab (rule set)

`screen-designer.html`. Tabs `Graph | Judge screen`; inside, `Pages | Elements | Templates`. The **starter layout** is generated from the graph (from `binds` for the bundled sets, from input types for a new set) and always valid.

### Pages (the designer)

Three fixed pages as a segmented control: **Start**, **Scoring**, **Summary and signing**. The centre is a **live preview of the real page** in a device frame (Tablet landscape / Tablet portrait / Phone). In design mode regions are outlined on hover and are keyboard focusable buttons; **clicking a region opens a pop-up with what can be set**: the Lack-of-progress stepper (label, which input it fills, minimum and maximum, show points per try), the round dots (what one round is per, ask what happened when a checkpoint is not reached, also show the evacuation zone in the last round), the map (which element types are tapped here, highlight the current stretch), the victims block (which input, limits from the map), the summary groups (order, which inputs), the captain's agreement text. Fixed things (the footer's End of game, the server-checked number, signing) open an explanation only. The preview updates live.

- **Not placed** inputs (on no page) are a to-do card beside the preview with "Add to…" choosing a page and region; unplaced inputs never block judging: they show under "Other inputs" at the end of the panel.
- **Checks**: Must fix / To do / Note pills, folded passes, each a button that selects the region in the preview.
- **Undo / Redo** (Ctrl+Z / Ctrl+Y), "Unsaved changes", **Save judge screen**, "Preview as the judge…", `⋯` menu with "Start again from a template…".
- **Save** names the consequence (D24): if the *rules* changed: "This applies to every round, including rounds already played. Saving re-scores 31 runs; the score of 16 changes, played and signed ones too. Their old scores stay in each run's history. [Show the runs]"; if only the layout changed: "Layout changes do not change any score."
- States: an input removed from the rules (a Note), a save conflict ("Someone saved after you opened it. Reload.").

### Elements (element types)

A list per league with: swatch and symbol, name, where it goes (on a tile, on a tile edge, on a wall), what scores it (`Ramp` input, `Victims` row, or `Not scored`), flags (*Robots may not enter*, *Counts as a wall for linear / floating*), and how many maps use it. **Add element type** and **Edit** open a form:

- **Name, colour, symbol, where it goes.**
- **Scored by**: *Not scored*, or an input of the rules. When the input is a list the form shows its **fields** and the values this type assigns. Example, Maze victims: *PHI victim* → Victim type = smiley, Victim state = harmed, Rescue kits allowed = 2; *PSI* → smiley, stable, 1; *OMEGA* → smiley, unharmed, 0; *Cognitive target* → other, state from the rings. *Identified* is entered by the judge on the map. A new victim kind (a future rule) is a new type with its own values.
- **How the judge enters it**: *Tap it on the map* or *Enter it in the panel*. This is the per-input decision, only here.
- **Flags**: *Robots may not enter*, *Counts as a wall for linear / floating*.

Built-in types can be edited (and reset to the committee's values) but not deleted; custom types can be deleted unless placed on a map. Not-scored built-ins: **Black tile** (no entry; counts as a wall for the linear / floating calculation), Start tile, Exit, Wall. Linear and floating are **not** types: they are computed.

### Templates

"Start from a template" lists the templates (`Rescue Line 2026 · Rescue committee`, a variant with the victims on a separate page, Maze, Simulation, `Our Line layout · Your tournament`), each with a one-line description and a small structure sketch, "Use this template" (confirm: "Replaces the current judge screen. Inputs the template does not know stay Not placed.") and, for your own, Rename / Delete; **Save the current judge screen as my template**. Committee templates come with the app and are updated with it (like the rule set library); yours stay yours.

### Default flows (starter layouts of the bundled sets)

| League | Scoring page |
|---|---|
| Line | One sequence, one round per checkpoint stretch (Lack of progress, Checkpoint reached) plus the last round from *Stretch from last checkpoint*, which also shows *Victims in the order rescued* and *Exit bonus reached* (D19). On the map: Gap, Speed bump, Intersection, Ramp, Obstacle, Seesaw. Start page: Showed up. Clock: Time. |
| Maze | Panel: *Lack of progress*, *Misidentified victims*, *Exit bonus reached*. The selected-tile card: blue-tile visits, the selected victim's kits (capped by its state), the computed Linear / Floating. On the map: Checkpoint, Speed bump, Ramp, Stair, Blue tiles (a ×n chip), Victims (Identified). Clock: Time. |
| Simulation | Panel: Score, Time, both typed from the simulator (the clock is a reference). No map. |

## C. The judge's flow

### 1. Run list (`run-list.html`)

The judge account sees **its** runs (the seats on `RunPerson`), by time. A running run is pinned first (**Continue**), the next pending run is highlighted (**Next up**, primary **Start**). Columns: time, field, team, map, round, status pill, offline state, action. Filter `To do | Done | All`. A `Scored` run shows "signatures missing" and **Get signatures**; a run re-scored by a rule change shows a **Rules changed** pill. Below 700 px the rows are cards. A banner says when the tablet is offline, has an unsent finished run, or a run is open on another tablet.

### 2. Start page (`start.html`)

- **Four checks**: *Inspection approved* (only when the tournament has inspections; read only from the existing gate), *Team name*, *Robot photo*, *Team photo*, each with **That's correct** (→ *Confirmed ✓*, Undo) and **Not correct…** (reason, note). **Not correct blocks the run** (D28): the card turns red with what to do ("Blocked: wrong robot photo. Ask the inspection desk to correct it."), **Check again** reloads it from the server, and the head judge (a result-staff user, `Cap.RESULTS_ENTER`) can **Continue anyway** with a required reason, which is logged on the run. "Another team is here" opens that team's run instead. **Confirm all** confirms the checks that are not blocked.
- **Run clock** (D9): status flag, elapsed time, time left, scheduled time and lateness, **Start clock** (confirm pop-up), **Correct the start time…** (minutes earlier, required reason). The limit is "from the rules' Time input".
- **No show** (confirm; score 0, locked, next run offered). If the team is absent the judge starts the clock; at the limit it stops, a banner says so and No show becomes the solid primary action.
- **Advance** ("Team is here · start scoring →"): enabled when every shown check is confirmed and none is blocked; it sets *Showed up* (the 5 points), sets the run to `running`, and opens the Scoring page with the clock still running.
- Portrait and phone: the clock card comes first.

### 3. Scoring page

- **Header**: breadcrumb, clock block (flag, elapsed, left, Start clock), the sync pill.
- **Map** (Line `line-score.html`, Maze `maze-score.html`): elements are chips with a check box and a full word, 52 px tall; tapping toggles. Tiles outside the current stretch stay tappable with a toast that names the stretch. The current stretch has a 4 px frame. **No side list repeats these elements** (D8).
- **Panel, Line**: *Stretch 2 of 4* heading with a status pill, round dots with ✓ / ✕, the stretch label and tiles, **Lack of progress** (− n + full width, 56 px) with "Try 2 · 3 points per tile", **Checkpoint n reached** (✓ Yes / ✕ No), previous / next. **No** asks "Robot moved on to the next checkpoint" or "The run ended here" (D18). The last round adds *Victims in the order rescued* (+ Live / + Dead with "counts / does not count yet") and *Exit bonus reached* (D19).
- **Panel, Maze**: the **selected tile** card (blue-tile visits − / +; the selected victim's kits with their cap; computed Linear / Floating and the points a victim there pays), run totals, progress. Black tiles show "Black tile · no entry" and cannot be scored.
- **Phone**: the panel first, the map under it as an overview; tapping a tile opens a bottom sheet with its elements.
- **Simulation** (`sim-score.html`): panel only; clock as a reference; Score (keypad); Time typed from the simulator; a clamp note.
- **Footer**: **Undo** (names what it takes back), **History**, **Score so far**, **End of game** (primary), then **Check and sign →** (D20).

### 4. Summary and signing page (`summary.html`)

On **Check and sign** the tablet sends the entries to the server and the page shows the **server's** number and breakdown (see below). Left, what was scored in the designer's order, each group with **Edit**. Right, the score, the breakdown (showed up, element points, stretch points, last stretch, exit bonus with its lack-of-progress sub-line, score before the multiplier, evacuation multiplier as `× 2.744 (1.4 ^ 3 victims counted)`, whole points). The judge signs (drawn pad; the logged-in submit is recorded too), then **Hand the tablet to the captain →** opens the full-screen captain view: score, at most eight plain lines, "You have 1 minute to read this and sign" (rule 8.1.3), a pad of at least 220 px, **I agree** / **I do not agree** (no default; the second needs a comment), *Captain cannot sign now…* (reason; status `Scored`). A change after signing clears the captain's signature.

### The signed number and the server's number

They should not differ, by construction:

- The tablet's bundle carries the **same graph version** the server uses and the JavaScript evaluator is proved equal to the Python one by shared fixtures (parity test in both suites).
- On **Check and sign**, when online, the tablet posts the entries and the server recalculates and returns its number and breakdown; the page shows **"Checked by the server · 420 ✓"** and that is what gets signed.
- Offline, the page shows "Calculated on this tablet · the server checks it when wifi is back. If its number is different, the server's number counts and the head judge is told." Signing is allowed.

The cases that are left, and what happens:

| Case | What happens |
|---|---|
| The tablet's number differs from the server's (a JavaScript / Python bug, or the bundle is stale) | Online: the page shows the server's number with a warning ("The server calculated 427, this tablet 420. The server's number counts. Tell the head judge: this should not happen") and signing continues with 427. Offline-signed: on arrival the server's number becomes the score, the run is flagged for the head judge, and the captain's signature keeps its audit record of the number signed. Either way the server's number is official. |
| The rules change after signing (D24) | The run is re-scored; the new score is official, rankings use it; the run shows "Signed with 420 under rules version 3 · now 435 under version 4", the date of the change, and a *Rules changed* pill; the signatures stay as they were. |
| The rules change while the judge is mid-run | The tablet checks the bundle version on every sync. A change that touches no input (constants, math) is taken over silently and the pre-calculation updates. A change that adds or removes an input shows a banner "The rules changed. Reload the screen: your entries are kept", and reloads from the saved entries. The submit is always scored by the server with the current rules. |

## Data model (a sketch; migration-free, see the end)

**Layout** (`RescueRuleSetVersion.layout`, JSON, `{"format": "rcj-judge-layout", "version": 2}`):

```jsonc
{
  "graph_hash": "9f3c…",
  "element_types": [                          // D25; built-ins ship with the library
    { "id": "ramp", "name": "Ramp", "symbol": "RMP", "colour": "#e8710a",
      "place": "tile", "builtin": true,
      "scored_by": { "input": "in_ramp" },                           // a ticks input: one row per element
      "enter": "map" },                                              // taps it on the map
    { "id": "phi", "name": "PHI victim", "symbol": "PHI", "place": "edge", "builtin": true,
      "scored_by": { "input": "in_victims", "values": { "type": "smiley", "state": "harmed", "kits_allowed": 2 } },
      "enter": "map" },
    { "id": "black", "name": "Black tile", "place": "tile", "builtin": true,
      "scored_by": null, "no_entry": true, "virtual_wall": true }    // not scored
  ],
  "inputs": {                                 // how the judge enters each graph input
    "in_exit":      { "enter": "panel" },
    "in_showed_up": { "enter": "start", "legacy": true },             // set when the run starts
    "time1":        { "enter": "clock" },
    "in_stretches": { "rows": "stretches",
                      "fields": { "tiles": "map",
                                  "lop": "judge", "reached": { "by": "judge", "legacy": true } } },
    "list1":        { "rows": "last_stretch", "fields": { "tiles": "map", "lop": "judge" } },
    "in_order":     { "rows": "added", "limit": { "kind": { "live": "map.live_victims", "dead": "map.dead_victims" } } },
    "in_victims":   { "rows": "element:victim",                      // Maze
                      "fields": { "type": "map", "state": "map", "tile": "map-computed",
                                  "scored": "judge-on-map", "kits": "judge" } }
  },
  "pages": {
    "start":   { "checks": ["inspection", "team", "robot_photo", "team_photo"], "advance_sets": ["in_showed_up"] },
    "scoring": { "rounds": { "over": ["in_stretches", { "input": "list1", "as": "last", "also": ["in_order", "in_exit"] }],
                             "fields": ["lop", "reached"], "highlight": true, "ask_on_no": true },
                 "labels": { "lop": "Lack of progress" }, "show_points_per_try": true },
    "summary": { "groups": [ { "title": "On the map", "inputs": ["in_gap", "…"] } ] }
  }
}
```

A scored element type's `scored_by.input` is the graph input it feeds and `values` the field values it assigns to the row of that placement; `enter` is `map` or `panel`. There is no `stop_when` (D18) and no `effective` (D24: rule and layout changes apply to every round).

**Map** (`RescueMap.definition`, unchanged for the built-in kinds so CMS import / export keeps working): tile flags as today, `isLinear` per cell (computed on save, as in the CMS), plus `elements: [{id, type, tile, edge?}]` for element types the organizer added. **Element ids** are stable: `<type>@<x>,<y>,<z>#<n>`. `tile.floating` does not exist.

**Judge input** (`RescueRun.judge_log`, version 2):

```jsonc
{ "v": 2,
  "start":  { "checks": { "team": true, "robot_photo": true, "team_photo": true },
              "blocked": [], "override": { "by": "…", "reason": "…" }, "advanced_at": "…" },
  "clock":  { "started_at": "…", "start_correction": { "minutes": 3, "reason": "…" }, "ended_at": "…", "seconds": 287 },
  "inputs": { "in_gap": { "gap@1,0,0#0": true },
              "in_stretches": { "cp:1": { "lop": 0, "reached": true }, "cp:2": { "lop": 1, "reached": false } },
              "list1": { "last": { "lop": 2 } }, "in_order": [ { "kind": "live" } ], "in_exit": false },
  "events": [ { "seq": 17, "t": "…", "op": "set", "input": "in_gap", "row": "gap@1,0,0#0", "value": true } ],
  "signatures": { "judge": { … }, "captain": { … },
                  "signed": { "score": 420, "rule_version": 3, "at": "…" } },   // audit only
  "score_history": [ { "rule_version": 3, "score": 420, "at": "…" }, { "rule_version": 4, "score": 435, "at": "…" } ],
  "breakdown": …, "earned": … }
```

`RescueRun.score` is always the **current** rules' result (D24). `signatures.signed` and `score_history` are the audit trail, read by the run page and the summary ("Signed with 420 under rules version 3 · now 435 under version 4"). The `layout` pin of round 1 is gone.

**From judge input to `run_value`** (`rescue/judge/values.py`, replacing the league adapters): for each graph input, take its layout entry: a `ticks` input becomes one `{done}` row per placed element of its element type in path or key order (weighted items repeat); a `tick`/`count`/`capped` takes the entered value; `time` takes the clock's seconds; a `list` takes its rows from the row source (checkpoints cut the path; placed victims; judge-added) and merges, per field, the value **from the map** (tiles in the stretch, victim type and state from the element type, tile type from the computed linear flag) with the value **from the judge** (by row id). The result is `{input node id: value}`, which is what `evaluate()` reads. Unknown element ids, missing rows and out-of-limit values are `InvalidJudgeLog`. The league adapters shrink to the **row builders**.

**Run state and signatures.** `RunSignature(run, role, name, image, signed_at)` (role `judge` or `captain`; the captain's row may instead hold `reason`, and holds `agrees` and `comment`). Run status: `pending` → `running` (Advance) → `scored` (Submit) → `signed` (both signatures); `no_show`. **Re-scoring**: `rules/rescore.py` today leaves signed runs, hand-corrected runs and runs without a judge log alone and re-scores only when asked. Under D24 it runs when a rule version is saved and re-scores **signed runs too**; runs without a judge log (imported, typed in by hand) cannot be and stay as they are, listed; Open question 2 asks about hand-corrected scores.

**Sync API** (judge pages only): `GET judge/runs/` (list and fresh bundles); `GET judge/runs/<id>/bundle` (run, team, photos, layout, graph, map rows, the draft); `PUT judge/runs/<id>/draft` (events from sequence number n; idempotent; `409` when another device changed the run); `POST judge/runs/<id>/check` (inputs → the server's score and breakdown, nothing stored as final); `POST judge/runs/<id>/submit` (inputs and signatures; the server recomputes and answers the authoritative score).

## Offline and flaky wifi: what is saved when

| Moment | Where | When |
|---|---|---|
| Run list opens | Tablet cache | The next three bundles (run, photos, layout, graph, map) are fetched; persistent storage is requested |
| Each tap, check, clock start/end | Tablet (IndexedDB), as an event | Immediately |
| Same | Server draft (`PUT draft`) | Within ~2 s, and again when wifi returns |
| Advance (Start page) | Tablet, then server | Sets `running`; works offline from the bundle |
| Score pre-calculation | Browser | On every change |
| Check and sign | Server when online (its number is shown); tablet when offline | See above |
| Signatures | Tablet | When drawn |
| Submit | Server | Offline: queued; the run stays open on the tablet until the server confirms; logging out is blocked while anything is unsent |
| No show | Tablet, then server | Offline: queued |
| Two devices on one run | Server | The second `PUT` gets `409`; the page says another tablet has the run |

**The header pill has six states**: *Saved on the server · 14:32:07*; *Saved on this tablet · waiting for wifi (3 changes)* (after 10 s without a connection); *Offline · everything is kept on this tablet*; *Submitted · waiting to send to the server*; *Another tablet has this run*; *Not saved · this tablet cannot store the run. Do not close this page* (storage failure; the page asks to be installed and for persistent storage). A run is never lost by a reload.

## When the rules or the map change after runs were judged

- **Rules change (graph, constants, element values)** → **D24**: saving a new rule version re-scores every run of the stage with it, played and signed ones included. The save dialog says how many scores change and lists them (the existing Re-score page). The re-scored value is official and rankings use it. Each run keeps `score_history` and the signing record, shown on the run and on the summary. Signatures are not touched. Runs without a judge log stay as they are (listed).
- **Layout only** (moving an input between pages, labels): no score changes, no re-score; "Layout changes do not change any score."
- **Judges mid-run**: see the table above.
- **Maps**: a map with judged runs is locked (D15); duplicate it to change it. Element ids are never reused for another type on one map. The linear / floating overlay recomputes on every edit of an unlocked map.
- **Removing an input** from the graph shows a Note in the designer ("input removed") and in the builder; judged runs keep the stored value.

## Public map designers (`/service/`) and the Simulation world designer

**What the old CMS had.** `/service` (routes/service.js, `views/service_home.pug`) served the map editors without login: Line (`/service/editor/line/:rule`), Maze (`/service/editor/maze/:rule`), Simulation 2025 (`/service/editor/simulation/2025`), Simulation 2026 (redirects to the new Erebus editor; the classic one stays at `/service/editor/simulation/2026/classic`). Editors keep the map in the browser and import / export JSON (and PNG, scoresheet PDFs); nothing is stored on the server.

**Erebus World Editor** (robocup-junior/erebus-world-editor, https://world.erebus.rcj.cloud/): a **static** Vue 3 + TypeScript + Vite site, no server, AGPL-3.0-or-later, made by the Rescue Simulation committee. It keeps maps in the classic editor's JSON (`cells` keyed `"x,y,z"` with tiles at odd coordinates, `roomTiles`, `startTile`, `area4Room`, `"rules": 2026`), has rules by year (2026, a 2027 draft), room checks (reachability, victim placement), 12 languages, and **exports Erebus world files** (`.wbt`) for Erebus 26 and 27. Details, sizes and format samples are in `erebus-notes.md`. The map JSON shares its lattice with the Maze map editor's `cells`, so a single map model underlies Maze and Simulation.

**Proposal.**

| Option | What | Cost | Verdict |
|---|---|---|---|
| a | Link to world.erebus.rcj.cloud only | none; no saving to a tournament, no integration | the fallback |
| **b** | **Serve the unmodified built editor under `/service/simulation/` and embed it in a stage's Worlds page through a small host-mode bridge** (postMessage: the editor announces itself, the host sends the map to load, the editor reports changes and offers the `.wbt` export) | a small upstream change (host mode) in the Erebus editor, a static-files route and a stage "Worlds" page | **recommended** |
| c | Port the editor into this repo | a large TypeScript app (6,000+ lines of model code, OpenCV room-4 reading), tracked against upstream | rejected |

- **Public access**: `/service/` lists "Map designers" (Line, Maze, Simulation) with no login; each is stateless (the map lives in the browser, import / export JSON, PNG, scoresheet PDF where the editor has it). Nothing is stored on our server for anonymous use, so there is nothing to moderate.
- **In a tournament**: a Simulation stage gets a **Worlds** page (like Maps): the same embedded editor with `Save to this stage`, `Duplicate`, `Download .wbt`, `Download JSON`, "Used by N runs" and the locked state (judged runs). Worlds are stored as `RescueMap`-like rows (the Simulation stage type is allowed to own maps; its judge screen stays panel only and shows the world's name; the run's map is optional). Line and Maze: the same builders in public mode have Geometry only (no rule set, so no element types), export JSON (CMS compatible) and PNG.
- **Licence**: AGPL means the served editor must offer its source and keep its notice; serving the **unmodified build as a separate static bundle with a visible "Source and licence" link** is the clean way, and the host-mode change goes upstream as a pull request. This repository has no `LICENSE` file at its root, so combining code is a question for the committee (Open question 6); the CMS maze algorithm is MIT (notice kept).
- Prototypes: `service-home.html`, `sim-designer.html` (`?mode=public|stage`, `?locked=1`), `service-line-maze.html`.

## Accessibility

- **Targets** 48 px in judge mode, 56 px for the main controls (steppers 76 × 56, Yes/No full width 56 px, element toggles 52–56 px). On a phone the map's chips turn into dots and a tile sheet carries the 56 px toggles.
- **Contrast** Filled orange uses `#c24814` (5.0:1 with white, #596); chips are dark text on white; done chips white on `#15803d` (5.0:1); text is `--ink` or the ok/warn/danger text tokens. **Never colour alone**: ticks show a check mark and the word, round dots show ✓ / ✕, pills have words, floating tiles are hatched and labelled. Aim for 7:1 for text on tinted rows in bright halls.
- **Focus** a 3 px blue ring on every control; toggles are buttons with `aria-pressed`; steppers announce their value; the sync pill, the score and the builder's counts are live regions.
- **Organizer tools** targets at least 32 px (24 px is the floor, WCAG 2.5.8), text 4.5:1; the map grid and the designer's preview regions are keyboard operable (arrows, Enter; regions are buttons); reordering keeps focus and announces the result; designer changes can be undone.
- **Zoom and text** layouts survive 200 % text; nothing needs a precise drag, a long press or a gesture; the signature pad has a typed-name fallback. Reduced motion respected.

## Responsive matrix

| Screen | Tablet landscape 1280 × 800 | Tablet portrait 800 × 1280 | Phone 390 | Desktop 1600 |
|---|---|---|---|---|
| Run list | table | table | cards | n/a |
| Start | checks left, clock right | clock first | clock first | n/a |
| Line scoring | map + panel | map fixed on top, panel scrolls | panel first, map below, tile sheet | n/a |
| Maze scoring | whole map + panel | map above panel | panel first, tile sheet | n/a |
| Simulation | two columns | one column | one column | n/a |
| Summary | items + score; captain view full screen | score first | score first | n/a |
| Map builder, Judge screen tab, public designers | stacked cards | stacked cards | checks only | three columns |

## Assumptions

- A1. The clock limit is the Time input's `limit`; the bundled 300 s for Line and Maze against the rules' 480 s is a rule-set question (Open question 4).
- A2. Every judge account sits on its runs through `RunPerson` as today.
- A3. Tournaments with inspections show the existing gate; a blocked robot blocks advancing, as `inspection_gate` does.
- A4. Robot and team photos come from the inspection record (`inspection.Photo`); a missing one shows "No photo" and is blocked until the inspection desk adds it. A tournament with no inspections shows only the team-name check.
- A5. A run is judged on one device.
- A6. No production data: layouts, map `elements` and computed `isLinear` are folded into the initial migrations / written on save; no data migration (AGENTS.md; no production yet, Portainer and local demos are wiped).
- A7. The 2026 Line rules apply as written; a regional tournament's local rules may differ, which is why 5.5.5, the evacuation round and the exit bonus come from the graph and the map.
- A8. The head judge is a user with `Cap.RESULTS_ENTER` on the league.

## Critiques and what changed

Two reviews by the ui-ux-designer agent (full texts next to the prototypes). Round 1 items (kept):

| Finding | Change |
|---|---|
| "No" at a checkpoint closed all later stretches (rule 5.5.5 lets the robot proceed after three failed tries) | D18 |
| The evacuation zone was a tab after all stretches (5.6.8 puts it in a stretch) | D19 |
| Pause and Reset on the clock; no end of game; a stopped clock looked running | D9 (round 2 goes further: a confirm pop-up and no stopping at all) |
| "Check and sign" was the loudest button during the run | D20 |
| Map chips 44 px, steppers clipped, Yes/No overflowing | 52 px chips, full-width 56 px controls |
| Captain pad two screens down; "agrees" preselected; edits after signing undefined | D13 |
| Offline pill missed three states | six states, delay, banner, persistent storage |
| Builder and designer: two tools, two "done" states; graph words on screen; a scoring rule hidden as a display setting; 0.3× preview; focus lost; no undo | Round 2: one tool decides (D22); plain wording (D23); the setting is gone (D18); the preview is the real page (D26); undo, focus kept |

Not taken in round 1 and since decided by the organizer: starting the clock automatically (the judge starts it, auto-start later); dropping the judge's drawn signature (both sign); one identity check instead of three (kept).

Round 2 reviews are listed with the prototypes; new screens (designer, element types, public designers) were not reviewed again and should be.

## Open questions

Each has the call made in this design and my recommended answer.

1. **"The clock cannot be stopped" vs End of game.** Rule 5.7 lets the team captain end the game early and the referee stops the time. *Recommended:* keep **End of game** as the one way to end before the limit (it records the game time; it is not a pause and cannot be undone), with the confirm pop-up at Start saying so.
2. **Hand-corrected scores when the rules change.** D24 makes the re-scored value official for every run. A score a person corrected by hand is an explicit decision. *Recommended:* the rule change re-scores it too, but the run shows "corrected by hand to 410 · the rules now give 435" and the head judge confirms or reapplies the correction, so a deliberate correction is never lost silently. Runs without a judge log (imported, typed) cannot be re-scored and are listed.
3. **Who may continue past a blocked start check?** *Recommended:* users with `Cap.RESULTS_ENTER` (the head judge), with a required reason logged on the run.
4. **Run limit 300 s vs 480 s.** *Recommended:* correct the bundled Line and Maze graphs to 480 (a rule-set change, which re-scores under D24); the screens only read it.
5. **Simulation worlds on runs.** *Recommended:* a Simulation stage owns worlds, a run may name one (optional), the judge screen shows its name; no map on the judge screen.
6. **Licence and hosting of the Erebus editor.** *Recommended:* option b with the unmodified bundle, a visible source link, and a host-mode pull request to the committee's repository; confirm this repository's own licence before any code is combined.
7. **Public designers: what is stored?** *Recommended:* nothing on our server for anonymous use (browser only, import / export); saving requires a tournament login.
8. **Element types per tournament or per rule set?** *Recommended:* per rule-set version (they carry input roles); a template carries them, so a tournament picks them up by choosing the template.
