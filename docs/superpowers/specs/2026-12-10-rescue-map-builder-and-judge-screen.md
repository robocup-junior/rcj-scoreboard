# Rescue judge screen, map builder, element types and public map designers (design)

Design only. Builds on the rule graph of #595 (`feat/rescue-rules-graph`: [graph design](2026-12-05-rescue-rule-graph-design.md), [format v4](2026-12-05-rescue-rule-graph-format.md), [math nodes](2026-12-08-rescue-rule-graph-math-nodes.md)). Plan: [../plans/2026-12-10-rescue-map-builder-and-judge-screen.md](../plans/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes (outside the repo): `project-map/judge-screen-prototype/index.html`, screenshots in its `shots/` folder, the two UX reviews in `critique-judge-flow.md` and `critique-builder-designer.md`, research notes in `erebus-notes.md`, the organizer's answers in `round2-brief.md`.

**Status.** Round 1 was written while the organizer was away (decisions marked as calls). Round 2 folded in the organizer's answers to the ten open questions and four new directions: computed linear/floating maze tiles, configurable element types, a designer built as fixed pages with a live preview and an in-place editor, and public map designers including the Simulation (Erebus) world editor. Round 3 folds in the organizer's answers to the eight questions of round 2 (End of game is the only early end; hand-corrected scores are overwritten; no override of a blocked start check; the run limit is changed in the rule builder, not here; worlds on a stage; our Line and Maze builders served under `/service/`; nothing stored for anonymous users) and the UX review of the round-2 screens ("Critiques and what changed"). Decisions are D1, D2, …; round 5 settled the rest ("Open questions"). The rules quoted are the Rescue Line 2026 rules (`line2026.pdf`, last updated 2026-03-29).

**Round 12 (Shape 32: the judge screens, one pull request).** The organizer settled the judge screens in three rounds of questions on [Shape 32](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/32): each stage holds its own judge screen, opened from a tile on the stage; templates come from a site library; score-affecting control rules stay on the rule set; judges find their runs in a Rescue runs tab of My schedule; both judge and captain sign; Submit locks the run. The section "Round 12" (D106 to D117) replaces what it contradicts in the rounds before it, and the plan is rewritten for one pull request.

**Round 8 (editor core, element library, drawn Line tiles).** One editor core for Maze and Line with all the Erebus mechanics, a site element library with tournament copies and types embedded in every map, drawn Line tiles with per-tile rule-set links, edge points and rotation, floor change as a built-in element, the map's time field removed. Round 8 replaces what it contradicts in earlier rounds (table "What round 8 replaces"); three points (years, which copy scores, locks) are proposals until the organizer confirms. See "Round 8" (D60 to D80).

**Round 7 (map builders, second round).** The organizer decided: the Maze builder follows the Erebus World Editor (walls on grid edges, automatic border), element types carry their attributes (Smiley and Cognitive victims in the new Rescue Maze 2027 set with a ring generator reused from the CMS; Maze 2026 keeps its letter victims as ordinary element types, nothing hard-coded), linear / floating is a computed attribute only where the rule set declares it, map-only types such as the black tile carry flags the algorithm reads, the Line builder gets elements from the rule set plus a tile editor and walls in the evacuation zone, maps have our own JSON format with no CMS import or export, maps need no rule set, and the public `/service/` builders need none either. D33 and the Simulation worlds are dropped. See "Round 7" (D38 to D52) and the open questions at the end.

**Round 6 (after the first two slices).** The organizer wants **no change to the rules or the bundled graphs**: slice S0 (two inputs added to Line 2026) is dropped and its PR closed. *Checkpoint reached* becomes a judge-screen control that scores nothing; *Showed up* follows from the flow (the judge advancing); and controls can carry **"When … is … → action" rules** kept in the layout (D36, D37).

**Round 5.** The organizer decided the last three open questions: (1) **the Erebus world editor is served by us, unmodified, under `/service/simulation/`** with a source link (option B, D33); the host-mode bridge goes to the upstream project as a pull request; the AGPL duties and the open licence question are written under "Licence of the served Erebus bundle"; (2) **the in-place editor is a docked inspector panel at the side, not a pop-up** (D34); (3) **the Judge screen tab shows the rule graph's Time limit read only** (D35). Slices that do not serve the Erebus bundle do not wait for the licence question.

## Intent

The rule graph says *what* is scored. It deliberately says nothing about *where* a judge enters it. #595 left that to "a later map builder / judge-screen designer": today's three judge screens (`judge_line.html`, `judge_maze.html`, `judge_simulation.html`) are hand-written per league and bound to the graph by adapter names (`binds`: `line.items.gap`, `maze.victims`, …) that live in code. A new input, or a duplicated one, scores its default for ever, because nothing can fill it.

This design makes the judge screen **data**:

- **Judge screen tab** on the rule set (next to *Graph*). It is the only place that decides per-input things. Three sections: **Pages** (the three fixed pages of the judge's screen with a live preview and an in-place editor), **Elements** (the element types: what can be placed on a map and which input each one feeds) and **Templates** (layouts shipped by the committee and your own).
- **Map builder.** On a map the organizer places elements from those types and draws the geometry. It decides nothing about inputs. For Maze, linear and floating tiles are computed from the walls.
- **The judge's flow** these produce: run list → start screen → scoring screen → summary with signatures.
- **Public map designers** (`/service/`): the Line and Maze builders without a tournament or rule set, reachable without login, as the old Rescue CMS offered them (Shape 23); Simulation worlds are a link to the Erebus World Editor.

## Goals

- A judge on a tablet scores a whole run (Line, Maze, Simulation) from the screen the organizer designed, with every graph input fillable.
- The organizer sees what is not yet placed on any page as one to-do list.
- The number the captain signs is the number the server calculated from the same rules the tablet used.
- A misclick is always one tap from undone.
- The bundled Line 2026, Maze 2026 and Simulation 2026 come with a ready layout and element types, so a new stage works the day it is made.
- A rule change applies to every run of the stage, played ones included, and each run keeps the history of its score.

## Non-goals

- Free-form screen design (colours, arbitrary positions, own widgets). The designer edits what the pages show; the app draws them.
- Changing the rule graph editor or any bundled graph. The judge screen only reads the rules (D37).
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
| **Layout** | The document with the element types, the pages' settings and where each input appears. Element types belong to the rule-set version (D60, D69); the cosmetic rest is stored on the rule set and bumps nothing. |
| **Template** | A layout the app ships (committee) or somebody saved. |

On screen the organizer never sees "link", "mode", "row source": one question per input, **"How does the judge enter it?"** (taps it on the map as *this element type*, or enters it in the panel).

## Decisions

Round 1 decisions are kept unless marked "changed" or "replaced".

| # | Decision | Why |
|---|---|---|
| D1 | Element types, page settings and input placement are one **layout** document stored on the rule set version next to the graph, never inside the graph | #595: the graph holds rules only |
| D2 | `binds` is replaced by the layout. The bundled graphs keep `binds` only as the starter-layout generator, then it is removed | One mechanism |
| D4 | How the judge enters an input, by type: `ticks` on the map (an element type) or in the panel (a checklist); `tick` in the panel (or a marker element); `count`, `capped`, `time` in the panel only. Decided **only** in the Judge screen tab | Organizer decision 1 |
| D5 | A `list` input has one row source and a source per field (from the map / entered by the judge); Elements assigns the map-side values (victim kinds), Pages the judge-side fields | Line stretches and Maze victims need exactly this |
| D6 | **Changed.** The flow frame is fixed: run list → **Start** page → **Scoring** page → **Summary and signing** page. The designer edits what each page shows, never removes a page | Every judge learns one flow; signing cannot be removed |
| D7 | Scoring page: map + side panel (Simulation: panel only). Landscape tablet: map left, panel right 380 px. Portrait tablet: map on top and fixed, the panel scrolls under it. Phone: the panel first, the map under it as an overview | Judges use tablets |
| D8 | **Changed (organizer 10).** Elements that can be tapped on the map are **not repeated in a side list**. The panel holds only what cannot be tapped on the map. On a phone the tiles are too small to hold chips: tapping a tile opens a bottom sheet with that tile's elements (a sheet, not a standing list). Blue-tile visits keep a − / + stepper on the selected-tile card because a count cannot be un-tapped | The map is the input; no double controls |
| D9 | **Changed (organizer 2, 3; round 3: 1).** One run clock for the run's slot. **The judge starts it; pressing Start opens a confirm pop-up ("Once started it cannot be paused or reset").** After that there is no Pause and no Reset; it runs to the limit or until the judge presses End of game, **the only way to end early** (the game ends and the game time is recorded: rule 5.7; it is not a pause). The start screen shows the scheduled time and how late it is; a start-time correction needs a reason and is logged. **The limit is the rule graph's Time input `limit`**: the screens read it, no screen sets it. Auto-start at the scheduled time is a later setting | Rules decide the time; a reset could wipe a running run |
| D10 | Undo is an event log: every change is an event with a sequence number; the Undo button names the last one; History lists the saved events | Undo is also the audit trail and the sync unit |
| D11 | Local first: every change is written to the tablet at once and sent in the background; the header says where it is saved (six states) | Flaky wifi must not cost a run |
| D12 | The browser pre-calculates with a JavaScript port of the graph evaluator, proved equal to the Python one by shared fixtures; **the browser uses the same graph version as the server** (the bundle carries it) | The judge sees a number offline |
| D13 | Both **judge and captain draw a signature** (organizer 4). Both → `Signed`. Judge only → `Scored`. The captain's step is a full-screen view, no default choice; a change after the captain signed clears the captain's signature | Rule 8.1.3 |
| D14 | **Replaced.** A run no longer pins a rule version for scoring: it stores what the judge entered, and its score is always the current rules' result. The rule version a run was last scored with is stored as it is today (`rule_version`) | Organizer 8 |
| D15 | Maps with judged runs stay locked (geometry and elements). Duplicate the map to change it | Same rule as today |
| D16 | **Replaced (organizer A).** Linear and floating tiles are **computed**, never set by hand (see "Maze: linear and floating tiles") | Same as the old CMS; fewer wrong answers |
| D17 | Judge-mode styling: 16 px text, 48 px targets with 56 px for the main controls, a darker orange for filled orange (`#c24814`, 5.0:1 with white) until #596 changes `--accent` | #596 |
| D18 | Checkpoint not reached does not end the run: *Robot moved on* / *The run ended here* (only the second closes later stretches). *Checkpoint reached* is a judge-screen control (D36), not a rule input: the graph pays every stretch by its lack of progress as it does today. The question and its two answers are fixed; what the answers do is a rule of the control (D36) | Rule 5.5.5 |
| D19 | The evacuation zone is part of the last stretch's round: that round also shows the victims and the exit; lack of progress there lowers the multiplier by 0.05 each | Rule 5.6.8 |
| D20 | End of game is the primary button while the game runs; Check and sign becomes primary after it | Avoid an early finish |
| D21 | **Replaced (organizer 6, correction).** The server's number is the official one and is shown to the judge **before** anyone signs (see "The signed number and the server's number") | A signature on a number nobody stands behind is worthless |
| D22 | **Replaced (organizer 1).** One tool decides: the rule set's **Judge screen** tab. The map builder only places elements and draws geometry; it has no inputs list, no links, no modes | One "done" state |
| D23 | Plain wording on screen: no `tick`, link, mode, row source | Organizers think in what the judge does |
| D24 | **Replaced (organizer 8, correction).** A rule change re-scores every run of the stage with the new rules, played and signed ones too; **the re-scored value is the official score of every run, rankings included**. The score at signing is kept only as an audit trail on the run | A clarification applies to everybody |
| D26 | **New (organizer C; round 5: docked).** The designer is the three fixed pages, each a live preview with an in-place editor: click an element in the preview and the **docked inspector panel** at the side shows what can be set (D34) | Edit what you see |
| D27 | **New (organizer 9).** Layout templates: the app ships templates from the committee, everybody can make their own | Starting point without lock-in |
| D28 | **New (organizer 5, 3).** "Not correct" on the start screen **blocks** the run until it is fixed (inspection, team name, robot photo, team photo). **Nobody can continue past a blocked check, not even the head judge**: it must be fixed (photo, team, inspection) before the run can start | The wrong robot must not be scored |
| D30 | **New (review).** One rule for an input on no page: yes/no and numbers show under "Other inputs"; an input that needs an element and has no element type is 0 for every run; both are To dos with the same words everywhere | A to-do must lead to its fix; "score 0" for a penalty quietly favours teams |
| D32 | **New (review).** Limits and the Team name check are rules, shown read only in the designer | A screen setting must not change points |
| D33 | **Dropped (round 7, D50).** The Erebus editor is not served by us; Simulation has no map builder | See "Round 7" |
| D34 | **New (round 5, organizer).** The in-place editor is a **docked inspector panel** beside the preview (never a pop-up): clicking an element in the preview selects it in the panel, and so does a Check or a Not placed entry; Esc clears the selection. The Not placed and Checks cards stay visible | A pop-up covers what you edit and moves around; a docked panel is stable and keyboard friendly |
| D35 | **New (round 5, organizer).** The Judge screen tab shows the **rule graph's Time input limit, read only** (e.g. "Run limit 08:00 · from the rules · change it in the rule builder"), on the Start page's clock card and the Scoring page's clock block, so the organizer sees what the judge's clock will do. It is never edited here (D9, D32) | One place decides the limit; the designer shows what the rules say |
| D36 | **New (round 6, organizer).** **Controls and conditions.** A *control* is something the judge taps that is not a graph input: *Checkpoint reached* (✓ Yes / ✕ No) is the first. It is created and placed in the designer, stored in the layout, and **scores nothing by itself**. A control can carry a small list of rules, **"When <control> is <value> → <action>"**, with three actions: **advance** (go on to the next round), **add N to an input** (for example one Lack of progress), **set an input to a value** (for example 3). They are applied in the browser and **recalculated by the server from the judge log** (the log holds the control values, never the effects). Rules that touch a score are rule-version data (D69) | The organizer wants "not reached → one more lack of progress" without touching the graph |
| D37 | **New (round 6, organizer).** **Showed up follows from the flow; no graph input is added.** The Start page's clock may be started although the team did not come. As long as the judge does not go on, the run has no scored result: it is a no show and scores 0 (the existing No show, locked). Advancing to the next page makes the run count as showed up. Line 2026 adds its 5 points to every run that is scored, as it does today (constant `fx_5.out` into `sum_raw`, no input), so the 5 points arrive when the judge advances and the run is scored. A graph that has a *Showed up* input of its own (Line Entry 2026, `in_showed`) gets it set to yes by Advance | The user does not want the rules changed; the flow already carries the meaning |

## The bundled graphs are not changed

Round 5 proposed two input additions to Line 2026 (*Checkpoint reached* as a stretch field with an If, *Showed up* as a tick with an If). The organizer decided against any change to the rules, so slice S0 and its PR are dropped. What they were for is done on the judge screen:

1. **Checkpoint reached** is a **control** (D36). Line 2026's `in_stretches` has the fields *Tiles* and *Lack of progress* only, and the graph pays every stretch by its lack of progress (5, 3, 1, 0 points a tile), whether the checkpoint was reached or not; that stays. The control is kept in the judge log per round (`controls.reached["cp:1"] = true | false`) and does what its rules say (see "Controls and conditions"). A graph that does have the field (Line Entry 2026 has `in_stretches.reached`) lets the control **fill** it: the layout's `fills` maps *Yes* to the tick.
2. **Showed up** is **the flow** (D37): no input. What was found: Line 2026 has no *Showed up* input and no judge-settable path to the 5 points. The 5 points are the Number `fx_5.out` ("Showed up: 5") added into `sum_raw.out` unconditionally. The score is therefore 5 or more for every run that is scored, and 0 for a run that is never scored. The judge screen makes that the rule: not advanced → no show, 0; advanced → scored, 5 included. (The old screens' *Showed up* check box is read by `adapters/line.py` as `line.showed_up`, but Line 2026 has no input bound to it, so the box scores nothing there.)

**The run limit is not a screen setting.** The screens read the rule graph's Time input `limit`; the organizer changes it in the rule builder when needed (the bundled graphs stay as they are). Saving such a change re-scores the stage like any rule change (D24).

## Maze: linear and floating tiles (computed)

**Source.** The old Rescue CMS (robocup-junior/rcj-rescue-cms, MIT) computes them in `public/javascripts/admin/mapEditor/mazeLinear.js` (289 lines, one `recalculate(state)` function, shared by its 2026 and 2026E editors), with tests in `test/mazeLinear.test.js`. The CMS scored victims with `mapTiles[coord].isLinear ? 5 : 15` (letter victims) and `? 10 : 30` (cognitive). This repo's maze editor draws walls and black tiles and checks reachability (`rescue_maze_map_editor.js`) but never computes `isLinear`; its judge screen asks the judge for a "linear" tick per tile. That tick goes away.

**The rule, as the CMS code states it.** Cells live on a lattice: tiles at odd x and y, wall cells at even ones. A wall cell and the walls it touches form chains. A **black tile and the start tile count as walled on all four sides** ("virtual walls"). Starting from the start tile's four neighbours and its eight diagonal wall positions, the algorithm follows every wall (real or virtual) that joins the walls reached before, and marks as **linear** the tiles on both sides of every wall of the chain. A wall that never joins the outer wall chain stays out of it, so tiles next to it are **floating**. A stairs/ramp tile that changes floor ignores the wall at its edge (`changeFloorTo`) and continues on the other floor. The same pass sets `reachable` for each tile (a flood from the start through openings). Nothing is computed until a start tile is set. Tiles along the outer wall are linear; the middle of an open field is floating.

**Design.**
- `rescue/maps/maze_linear.py` (a port, with the CMS tests ported and credited, MIT notice kept; walked with a stack and in coordinate order, so the answer does not depend on how a stored map orders its cells) is authoritative: it runs when a maze map is saved and stores `isLinear` per tile in `definition.cells` as the CMS did (so CMS import/export keep working). The server recomputes on save and ignores a client-sent `isLinear`.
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

Three fixed pages as a segmented control: **Start**, **Scoring**, **Summary and signing**. The centre is a **live preview of the real page** in a device frame (Tablet landscape / Tablet portrait / Phone). In design mode regions are outlined on hover and are keyboard focusable buttons; **clicking a region selects it in the docked inspector panel at the side of the preview, which shows what can be set** (D34; clicking another region, or a Check or Not placed entry, switches it; the Not placed and Checks cards stay in view; Esc clears the selection; clicking an element inside the preview selects it in the panel): the Lack-of-progress stepper (label, which input it fills read only, whether to show the points per try; its limit is read only, "from the rules" with a link to the graph), the round dots (what one round is per, ask what happened when a checkpoint is not reached, also show the evacuation zone in the last round), the map (which element types are tapped here, highlight the current stretch), the victims block (which input, limits from the map), the summary groups (order, which inputs), the captain's agreement text. Fixed things (the footer's End of game, the server-checked number, signing) open an explanation only. The preview updates live.

- **Not placed** inputs (on no page) are a to-do card beside the preview with "Add to…" choosing a page and region. **One rule (D30)**: a yes/no or a number not on a page shows under "Other inputs" at the end of the panel (a To do, judging never blocks); an input that needs an element (one per element) with no element type fills nothing, so it is 0 for every run (a To do with the action "Make an element type “Tunnel”").
- **Regions**: editable regions are outlined in accent dashes with a tag ("Lack of progress · change"), fixed ones in grey dots ("Fixed"), regions changed from the template carry a dot; the outlines are on by default. Fixed regions open plain text, no disabled controls. The preview is one Tab stop with arrow keys between regions; names carry the current value; the Undo button names what it undoes. `Fit | Actual size` and a `State` pick list (Normal, Offline, Blocked check, Run ended here, Server differs) test labels in the states that matter.
- **Checks**: Must fix / To do / Note pills, folded passes, each a button that selects the region in the preview.
- **Undo / Redo** (Ctrl+Z / Ctrl+Y), "Unsaved changes", **Save judge screen**, "Preview as the judge…", `⋯` menu with "Start again from a template…".
- **Save** (D69): a layout-only save (labels, order, pages) saves directly with "Saved. No score changes.", shows "Judge screen saved 14:32" and does not bump the rules version. A change the evaluator reads (element values, score-affecting flags) opens a dialog titled "Save and re-score 31 runs?" in warn styling: what changed; the effect ("16 scores change: 9 signed, 2 corrected by hand (the correction is overwritten). Rankings of Round 1 and Round 2 change for 3 teams."); "Old scores stay in each run's history."; buttons "Show the 16 runs", "Cancel", "Re-score 31 runs".
- **What is a rule, not a screen setting (D32)**: limits (Lack of progress, the run limit), the **Time limit** (D35) and the Team name check are not editable here; they are shown read only with a link to the graph. The photo checks follow the tournament (shown when it has inspection photos). Element-type values that change points carry a "Changes scores" pill.
- States: an input removed from the rules (a Note), a save conflict ("Someone saved after you opened it. Reload.").

### Controls and conditions (D36)

**Controls.** *Add a control* in the Pages designer makes a yes/no control (name, which page and region it appears in, per round or once). The Line starter layout has *Checkpoint reached* in every round. A control scores nothing: it has no graph input behind it unless the graph has a matching field and the layout says `fills` (Line Entry).

**Rules, in the docked inspector (D34).** Selecting a control shows, under its label and place, a list of rules:

```text
When  Checkpoint reached  is  Yes   →  Advance to the next round
When  Checkpoint reached  is  No    →  Add 1 to  Lack of progress
                                       Set  ▾  Lack of progress  to  3
                                       [+ Add a rule]   [+ Add an action to this rule]
```

Each rule is *when <control> is <value>* followed by an action (stored as `{is, do: [actions]}`; the inspector lists one action per row, and rows with the same value stack). The three actions:

| Action | What it does | Applies to |
|---|---|---|
| **Advance** | Goes on to the next round (or the next page after the last round). The judge can still go back. A screen movement: no score effect and not recomputed by the server | the control's round |
| **Add N to an input** | The input's value is the judge's own entry plus N, for the control's own row (the stretch the control is on) when the input is a list field, or the whole input when it is a count | Count, Capped count, a List's number or count field |
| **Set an input to a value** | The input's value is that value, whatever the judge entered; the judge's stepper shows the value locked, with the reason | the same |

**Semantics (so browser and server agree).**
- The judge log holds the **control values** (`controls.<id>.<row>` = `true`/`false`/unset), and the **events** that changed them. It never holds the effect.
- The effect is **derived**: for each input, start from the judge's own entry; apply every rule whose control is currently at its value, in layout order: *add* adds (they sum), *set* replaces (a later set beats an earlier one; set beats add). So tapping No then Yes again removes the effect, **Undo** takes it back, and a re-score or a server check gets the same number from the same log.
- The browser derives it with `static/js/judge/controls.js`, the server with `rescue/judge/controls.py`, both before the graph is evaluated; a parity test runs the same fixtures through both (`rescue/tests/fixtures/judge_controls.json`).
- A derived value is clamped to the input's limits like a typed one; an action that cannot produce a legal value is a **Must fix** at save.
- *Advance* is a screen action: when the control is set from another device or a re-score, nothing moves.

**Where it is stored and how it is versioned.** In the layout under `controls` (not in the graph). The rules that touch a score (*add*, *set*) are part of the score-affecting layout (D69): saving them bumps the rule version, shows a "Changes scores" pill on the control, and opens the "Save and re-score N runs?" dialog. A control's label, place and an *advance*-only rule are cosmetic.

**Checks** (Must fix / To do / Note): the input of an action is not in the graph (Must fix); the value is outside the input's limits or not whole (Must fix); a control's rule targets a list field of a row source the control is not on (Must fix); two controls *set* the same input (Note: the later wins); an *advance*-only rule on the last round (Note). A control with no rules is fine.

### Elements (element types)

A list per league with: swatch and symbol, name, where it goes (on a tile, on a tile edge, on a wall), what scores it (`Ramp` input, `Victims` row, or `Not scored`), flags (*Robots may not enter*, *Counts as a wall for linear / floating*), and how many maps use it. **Add element type** and **Edit** open a form:

- **Name, colour, symbol, where it goes.**
- **Scored by**: *Not scored*, or an input of the rules. When the input is a list the form shows its **fields** and the values this type assigns. Example, Maze victims: *PHI victim* → Victim type = smiley, Victim state = harmed, Rescue kits allowed = 2; *PSI* → smiley, stable, 1; *OMEGA* → smiley, unharmed, 0; *Cognitive target* → other, state from the rings. *Identified* is entered by the judge on the map. A new victim kind (a future rule) is a new type with its own values.
- **How the judge enters it**: *Tap it on the map* or *Enter it in the panel*. This is the per-input decision, only here.
- **Flags**: *Robots may not enter*, *Counts as a wall for linear / floating*.

Built-in types can be edited (and reset to the committee's values) but not deleted; custom types can be deleted unless placed on a map. Not-scored built-ins: **Black tile** (no entry; counts as a wall for the linear / floating calculation), Start tile, Exit, Wall. Linear and floating are **not** types: they are computed.

### Templates

"Start from a template" lists the templates (`Rescue Line 2026 · Rescue committee`, a variant with the victims on a separate page, Maze, Simulation, `Our Line layout · Your tournament`), each with a one-line description and a small structure sketch, "Use this template" (confirm: "Replaces the current judge screen. Inputs the template does not know stay Not placed.") and, for your own, Rename / Delete; **Save the current judge screen as my template**. Committee templates come with the app (like the rule set library); **a screen made from one never changes by itself**: it shows "Started from Rescue Line 2026 (committee) · 3 changes" and, when the committee updates it, "Update available · See what changed · Update". Only this league's templates are listed. **A template never removes an element type that is placed on a map**; the confirm lists what changes ("Replaces: pages and labels. Keeps: your 2 element types (Bridge is on 1 map). Changes scores: Lack of progress limit 3 → none."), the button reads "Replace the judge screen", the toast offers Undo, and "Preview" loads a template into the Pages preview behind a banner before anything is written.

### Default flows (starter layouts of the bundled sets)

| League | Scoring page |
|---|---|
| Line | One sequence, one round per checkpoint stretch (Lack of progress, Checkpoint reached) plus the last round from *Stretch from last checkpoint*, which also shows *Victims in the order rescued* and *Exit bonus reached* (D19). On the map: Gap, Speed bump, Intersection, Ramp, Obstacle, Seesaw. Start page: no input (Advance makes the run count as showed up, D37). Control: *Checkpoint reached* with its rules (D36). Clock: Time. |
| Maze | Panel: *Lack of progress*, *Misidentified victims*, *Exit bonus reached*. The selected-tile card: blue-tile visits, the selected victim's kits (capped by its state), the computed Linear / Floating. On the map: Checkpoint, Speed bump, Ramp, Stair, Blue tiles (a ×n chip), Victims (Identified). Clock: Time. |
| Simulation | Panel: Score, Time, both typed from the simulator (the clock is a reference). No map. |

## C. The judge's flow

### 1. Run list (`run-list.html`)

The judge account sees **its** runs (the seats on `RunPerson`), by time. A running run is pinned first (**Continue**), the next pending run is highlighted (**Next up**, primary **Start**). Columns: time, field, team, map, round, status pill, offline state, action. Filter `To do | Done | All`. A `Scored` run shows "signatures missing" and **Get signatures**; a run re-scored by a rule change shows a **Rules changed** pill. Below 700 px the rows are cards. A banner says when the tablet is offline, has an unsent finished run, or a run is open on another tablet.

### 2. Start page (`start.html`)

- **Four checks**: *Inspection approved* (only when the tournament has inspections; read only from the existing gate), *Team name*, *Robot photo*, *Team photo*, each with **That's correct** (→ *Confirmed ✓*, Undo) and **Not correct…** (reason, note). **Not correct blocks the run** (D28): the card turns red with what to do ("Blocked: wrong robot photo. Ask the inspection desk to correct it.") and **Check again** reloads it from the server. **There is no override: nobody, not even the head judge, can start the run until the check is fixed** (photo, team name, inspection). The server refuses Advance too. "Another team is here" opens that team's run instead. **Confirm all** confirms the checks that are not blocked.
- **Run clock** (D9): status flag, elapsed time, time left, scheduled time and lateness, **Start clock** (confirm pop-up), **Correct the start time…** (minutes earlier, required reason). The limit is "from the rules' Time input".
- **No show** (confirm; score 0, locked, next run offered). If the team is absent the judge starts the clock; at the limit it stops, a banner says so and No show becomes the solid primary action.
- **Advance** ("Team is here · start scoring →"): enabled when every shown check is confirmed and none is blocked; it makes the run count as showed up (D37: until then the run is a no show and scores 0; where the graph has a *Showed up* input, Advance sets it to yes), sets the run to `running`, and opens the Scoring page with the clock still running.
- Portrait and phone: the clock card comes first.

### 3. Scoring page

- **Header**: breadcrumb, clock block (flag, elapsed, left, Start clock), the sync pill.
- **Map** (Line `line-score.html`, Maze `maze-score.html`): elements are chips with a check box and a full word, 52 px tall; tapping toggles. Tiles outside the current stretch stay tappable with a toast that names the stretch. The current stretch has a 4 px frame. **No side list repeats these elements** (D8).
- **Panel, Line**: *Stretch 2 of 4* heading with a status pill, round dots with ✓ / ✕, the stretch label and tiles, **Lack of progress** (− n + full width, 56 px) with "Try 2 · 3 points per tile", **Checkpoint n reached** (a control: ✓ Yes / ✕ No; its rules apply at once, D36), previous / next. **No** asks "Robot moved on to the next checkpoint" or "The run ended here" (D18). The last round adds *Victims in the order rescued* (+ Live / + Dead with "counts / does not count yet") and *Exit bonus reached* (D19).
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

**Layout** (`RescueRuleSet.layout`, JSON; its score-affecting part (`element_types[].scored_by`, flags that alter linear/floating) is hashed into the rule version, the rest is cosmetic and bumps nothing; `{"format": "rcj-judge-layout", "version": 2}`):

```jsonc
{
  "graph_hash": "9f3c…",
  "element_types": [                          // D60; built-ins ship with the library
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
  "controls": {                               // D36: taps that are not graph inputs; kept in the layout
    "reached": { "label": "Checkpoint reached", "kind": "yesno", "per": "round",
                 "fills": null,                                          // Line Entry: { "input": "in_stretches", "field": "reached" }
                 "when": [ { "is": true,  "do": [ { "op": "advance" } ] },
                           { "is": false, "do": [ { "op": "add", "input": "in_stretches", "field": "lop", "n": 1 } ] } ] }
  },
  "inputs": {                                 // how the judge enters each graph input
    "in_exit":      { "enter": "panel" },
    "time1":        { "enter": "clock" },
    "in_stretches": { "rows": "stretches",
                      "fields": { "tiles": "map",
                                  "lop": "judge" } },
    "list1":        { "rows": "last_stretch", "fields": { "tiles": "map", "lop": "judge" } },
    "in_order":     { "rows": "added", "limit": { "kind": { "live": "map.live_victims", "dead": "map.dead_victims" } } },
    "in_victims":   { "rows": "element:victim",                      // Maze
                      "fields": { "type": "map", "state": "map", "tile": "map-computed",
                                  "scored": "judge-on-map", "kits": "judge" } }
  },
  "pages": {
    "start":   { "checks": ["inspection", "team", "robot_photo", "team_photo"], "advance_sets": [] },   // inputs Advance sets to yes: only a graph with its own Showed up input (Line Entry: ["in_showed"])
    "scoring": { "rounds": { "over": ["in_stretches", { "input": "list1", "as": "last", "also": ["in_order", "in_exit"] }],
                             "fields": ["lop"], "controls": ["reached"], "highlight": true, "ask_on_no": true },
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
              "blocked": [], "advanced_at": "…" },
  "clock":  { "started_at": "…", "start_correction": { "minutes": 3, "reason": "…" }, "ended_at": "…", "seconds": 287 },
  "inputs": { "in_gap": { "gap@1,0,0#0": true },
              "in_stretches": { "cp:1": { "lop": 0 }, "cp:2": { "lop": 1 } },
              "list1": { "last": { "lop": 2 } }, "in_order": [ { "kind": "live" } ], "in_exit": false },
  "controls": { "reached": { "cp:1": true, "cp:2": false } },        // D36: values only; effects are derived
  "events": [ { "seq": 17, "t": "…", "op": "set", "input": "in_gap", "row": "gap@1,0,0#0", "value": true } ],
  "signatures": { "judge": { … }, "captain": { … },
                  "signed": { "score": 420, "rule_version": 3, "at": "…" } },   // audit only
  "score_history": [ { "rule_version": 3, "score": 420, "at": "…" }, { "rule_version": 4, "score": 435, "at": "…" } ],
  "breakdown": …, "earned": … }
```

`RescueRun.score` is always the **current** rules' result (D24). `signatures.signed` and `score_history` are the audit trail, read by the run page and the summary ("Signed with 420 under rules version 3 · now 435 under version 4"). The `layout` pin of round 1 is gone.

**From judge input to `run_value`** (`rescue/judge/values.py`, replacing the league adapters): for each graph input, take its layout entry: a `ticks` input becomes one `{done}` row per placed element of its element type in path or key order (weighted items repeat); a `tick`/`count`/`capped` takes the entered value; `time` takes the clock's seconds; a `list` takes its rows from the row source (checkpoints cut the path; placed victims; judge-added) and merges, per field, the value **from the map** (tiles in the stretch, victim type and state from the element type, tile type from the computed linear flag) with the value **from the judge** (by row id). The layout's control rules are then applied (`rescue/judge/controls.py`: add, set; see "Controls and conditions") and the result is `{input node id: value}`, which is what `evaluate()` reads. Unknown element ids, missing rows and out-of-limit values are `InvalidJudgeLog`. The league adapters shrink to the **row builders**.

**Run state and signatures.** `RunSignature(run, role, name, image, signed_at)` (role `judge` or `captain`; the captain's row may instead hold `reason`, and holds `agrees` and `comment`). Run status: `pending` (no show if never advanced: score 0) → `running` (Advance: the run counts as showed up) → `scored` (Submit) → `signed` (both signatures); `no_show`. **Re-scoring**: `rules/rescore.py` today leaves signed runs, hand-corrected runs and runs without a judge log alone and re-scores only when asked. Under D24 it runs when a rule version is saved and re-scores **signed runs and hand-corrected runs too**: the new value **overwrites** a hand correction and `score_history` keeps the old value (marked "corrected by hand"); runs without a judge log (imported, typed in by hand) cannot be re-scored and stay as they are, listed.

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

- **Rules change (graph, constants, element values)** → **D24**: saving a new rule version re-scores every run of the stage with it, played and signed ones included. The save dialog says how many scores change, that hand-corrected ones are overwritten too, and lists them (the existing Re-score page). The re-scored value is official and rankings use it. Each run keeps `score_history` and the signing record, shown on the run and on the summary. Signatures are not touched. Runs without a judge log stay as they are (listed).
- **Layout only** (moving an input between pages, labels): no score changes, no re-score; "Layout changes do not change any score."
- **Judges mid-run**: see the table above.
- **Maps**: a map with judged runs is locked (D15); duplicate it to change it. Element ids are never reused for another type on one map. The linear / floating overlay recomputes on every edit of an unlocked map.
- **Removing an input** from the graph shows a Note in the designer ("input removed") and in the builder; judged runs keep the stored value.

## Round 7: map builders, second round (Maze after the Erebus World Editor, Line tile editor, our own map format)

Decisions of the organizer (round 7), then the design. **Calls** are mine and marked; they are open to change. The public builders are Prehistoriq [Shape 23](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/23) (must-haves 1, 2, 3, 6, 7, 8); this section is their design.

### What changed (D38 to D52)

| # | Decision | Why |
|---|---|---|
| D38 | **Our own map format** (`rcj-rescue-map`, version 2, section "The map format v2"). **No CMS import or export any more.** A map exports to a JSON file and imports from one, and round-trips unchanged. Erebus's format is a model, not a target | The CMS format ties maps to CMS names (`PHI`, `isLinear`, `tileType`, `rampPoints`) and to a lattice nobody else uses |
| D39 | **Maze walls sit on grid edges only**, horizontal and vertical, as in the Erebus World Editor. **The field's border walls are set automatically** and cannot be removed; the lattice of odd and even coordinates goes away | One wall model; a border that is always right |
| D44 | **Cognitive target generator, reused from the CMS.** The old Rescue CMS (robocup-junior/rcj-rescue-cms, MIT, Fredrik Lofgren) has a cognitive-target generator for its Maze map (`public/javascripts/cognitive_target.js` draws the five rings; the generator is in its Maze editor). It is **reused and credited as `mazeLinear.js` was** (MIT notice kept) and restyled to our design. The element type stays modifiable: the host adds an element, says it is a cognitive target and names it; the host **pre-selects a state or has one generated at random** (Harmed, Stable, Unharmed or Fake), then places it. The state name stays editable as part of the element type. The pattern is stored; Regenerate draws another; rings can be edited by hand and the state follows | Round 7 |
| D46 | **The Line evacuation zone gets walls**, drawn with the same edge-wall tool as Maze, **only on edges that touch an evacuation-zone tile** (organizer) | Rule 5.6.8 (the evacuation zone) and the committee's zone builds |
| D48 | **`/service/` builders need no rule set**: pick Line or Maze and build; nothing is stored on the server; the map is a JSON download and import. Inside a tournament the same builder saves into the stage | Shape 23 must-haves 1, 2 |
| D50 | **D33 and the Simulation parts of P2 are dropped.** Simulation has no rule set and no map builder; the `/service/` page links to https://world.erebus.rcj.cloud/ (Shape 23 must-haves 7, 8). A Simulation run keeps its typed score and time. The Simulation rule sets are removed in a separate PR | Round 7: "we only then have one system where you could build the world and the map" |
| D51 | **Element placements the rule set no longer knows stay on the map** (type kept, link empty, shown plainly as "not linked"). Nothing is deleted when a rule set changes | A map must outlive a rule change |
| D52 | **Existing CMS-format maps are not converted.** Nothing is deployed; local demos are wiped or re-drawn | No production data (A6) |
| D53 | **PDF export of a map's cognitive targets** (organizer): each target of the map printed at size, with a label saying which state it is (otherwise nobody can tell them apart when printed). Uses the CMS ring drawing as circles, like `map_render.py` does for the scoresheet | Round 7 |
| D54 | **The public builder keeps the map being drawn in the browser** (`localStorage`, on that computer only) with a leave warning; nothing is stored on the server (organizer) | Shape 23 |
| D55 | **The Erebus cut is accepted** as written in "Erebus features: in and out" (organizer) | Round 7 |
| D56 | **Line route algorithm** (organizer). Like M1 for the Maze, the Line builder works out **the robot's route** along the line per the rules: from the start tile, tile by tile through each checkpoint stretch, past the evacuation zone, to the exit, following the green markers at intersections and turning round at dead ends. The result is **stored with the map** (a `route` list, computed on save like `isLinear`) and **lists every element passage in order, repeats included**, each with its direction. The judge screen (S2, S6) reads the same passages | The route is the course; the judge's rows and the maximum score both need it |
| D57 | **Rule for repeated passages (decided by the organizer).** Line rules 5.6 rule 4 (2026 final and 2027 final, same text): each gap, speed bump, intersection, dead end, ramp, obstacle and seesaw "can only be scored once **per intended direction** through the course. Points are not awarded for subsequent attempts". So an element on a tile the route drives over again **in the other direction scores again**, once per direction; a repeat in the same direction does not, and a retry after a lack of progress does not. A passage is (tile, element, entry side to exit side); the judge screen gets one tickable row per distinct passage direction. **A tile crossed on two different branches (N to S, then E to W) counts as two directions and scores twice.** Evacuation-zone hazards never score (5.6 rule 5); retries after a lack of progress never score a hazard again | The organizer believed repeats "score again, just as normal"; the rules say once per direction |
| D58 | **Path checks in the builders** (organizer). **Line:** the route reaches the evacuation zone and the exit, every placed tile is on the route or connected to it, and no dead end is left without a rule-conform way out. **Maze:** the reachability check is extended: from the start every checkpoint and every victim is reachable, and the way back to the start exists where the rules need it (the exit bonus asks the robot to stand on the start tile). Each problem is a Must fix in the Checks panel with the offending tiles highlighted | "Is the path possible" |
| D59 | **Maximum score of a map is a perfect run** (organizer). For a map with a rule set the builder derives the values a judge would enter if everything succeeded (every element passed or identified, from the route and the placements) **through S2's `build_values`**, and evaluates the stage's rule graph with them: **the same code path the judge screen will use**, one implementation. It shows "Maximum score with <rule set>: N" with a breakdown on expand. The judge screen later reuses it ("tick everything" gives the same number). Without a rule set (the public builder) it is not shown; whether the public builder should get one is an open question on Shape 23 | One implementation of "what a run is worth" |

D16 (linear / floating computed) stands. Element types, their attributes and the standard palette are in D60 to D64 and D71; the public builders are D48. D33 is dropped (D50).

### Victims in the rules (cited)

- **Maze 2027** ("RoboCupJunior Rescue Maze Rules 2027", final, last updated 2026-11-25, https://rescue.rcj.cloud/events/2027/Rules/RCJRescueMaze2027-final.pdf), section 4.4.6, rule 2: a victim is a smiley victim and/or a cognitive victim, in one of three states (harmed, stable, unharmed). Rule 3: smiley face emoji; **harmed = sad face, stable = neutral face, unharmed = happy face**. Rule 4: a cognitive victim is five concentric rings (innermost 1 cm, each next 1 cm larger), each coloured **black -2, red -1, yellow 0, green 1, blue 2**; the value is the sum of the five rings; **harmed = 2, stable = 1, unharmed = 0**. Rule 6: objects that look like victims but are not victims may be on the field. Section 6.7: victim on a linear tile 5 (smiley) / 10 (cognitive), on a floating tile 15 / 30. Rule 4.3.x: "For consideration of linear/floating tiles black tiles shall be considered a wall."
- **Maze 2026** ("RoboCupJunior Rescue Maze Rules 2026", final, https://junior.robocup.org/wp-content/uploads/2026/02/RCJRescueMaze2026-final.pdf), section 3.6: **letter victims** (Phi harmed, Psi stable, Omega unharmed) and cognitive targets; rule 7: "Adjacent rings of the same color are not merged. The robot must always consider each of the 5 rings separately and sum the value for all 5 rings"; harmed = 2, stable = 1, unharmed = 0; rule 4: objects with "values that do not represent a health status" are not victims.
- **"Fake".** Neither document names it. The bundled rule set and the code call a sum outside 0, 1 and 2 **dummy** (`RESCUE_MAZE_COGNITIVE_STATUS_DUMMY`). **Call:** the builder says **Fake** on screen (the organizer's word) and stores `"fake"`; the cited rules call it "an object that is not a victim".
- **Decided (organizer):** Smiley and Cognitive are 2027; 2026 keeps the letters. Both rule sets share one graph: victim type and state, linear and floating, the same points (5 / 15 and 10 / 30), the same rescue kits (harmed 2, stable 1, unharmed 0), blue tile 30, speed bump 5, ramp 10, stair 10, checkpoint 10 in both sets of rules. Only the marker on the map differs (R8-1).

### Element types: attributes, map-only types, flags (D61, D63, D64, D71)

The element type of the layout (S1) gets three additions:

```jsonc
{ "id": "cognitive", "name": "Cognitive target", "place": "edge", "builtin": true,
  "scored_by": { "input": "in_victims", "values": { "type": "other" } },     // empty/null without a rule set
  "attributes": [
    { "key": "rings", "label": "Rings", "kind": "rings",
      "rings": { "colours": { "K": -2, "R": -1, "Y": 0, "G": 1, "B": 2 },
                 "states": { "harmed": 2, "stable": 1, "unharmed": 0 }, "other": "fake" },
      "decides": "state" },
    { "key": "state", "label": "State", "kind": "choice",
      "options": ["harmed", "stable", "unharmed", "fake"], "source": "rings" } ],
  "flags": {} }
{ "id": "smiley", "place": "edge", "scored_by": { "input": "in_victims", "values": { "type": "smiley" } },
  "attributes": [ { "key": "state", "label": "State", "kind": "choice",
                    "options": ["harmed", "stable", "unharmed"], "source": "map" } ] }
{ "id": "black", "place": "tile", "builtin": true, "scored_by": null,
  "attributes": [], "flags": { "no_entry": true, "virtual_wall": true } }
{ "id": "checkpoint", "place": "tile", "attributes": [ { "key": "tile_kind", "kind": "computed",
  "source": "computed:tile_kind", "label": "Linear or floating" } ] }
```

- **`attributes[].source`** says who fills the value: `map` (the organizer in the builder), `rings` (read from another attribute by the rule in the type), `computed:tile_kind` (the algorithm; read only in the inspector), `judge` (entered while judging, never in the builder; shown only as a note). The inspector draws one control per `map` attribute by `kind` (`choice`, `number`, `tick`, `rings`) and nothing else; a computed one is a read-only line. A kind the builder does not know is shown as read-only text, never as an error.
- **Linear / floating** is an attribute of the types that earn by it (victims; the judge rows read it). Where a rule set does not declare it, the builder shows no "Floating" hatching and no linear / floating counts for that map, and `maze_linear.recalculate` is not asked for a tile kind. The reachability check and the start-tile check do not depend on it.
- **Flags** (`virtual_wall`, `no_entry`) are read by the algorithms from the types in force: `maze_linear.recalculate(definition, types)` treats a tile whose type has `virtual_wall` as walled on all four sides (today: hard-coded black). Without a rule set the standard set's flags apply, so a public Maze map gets the same answer as a tournament map.
- **The palette** of a map with a rule set is the rule set's element types **plus** the map-only standard types (Black tile, Start tile) the rule set does not define; of a map without one it is the **standard set** (the starter types of the bundled sets with `scored_by` empty). A rule set that adds a `ticks` input still adds a placeable marker, as now (S1). **Call:** a rule set may override a map-only type by id (to change its flags); it cannot delete Black tile, only flag it off.

### Maze builder after the Erebus editor (D39, D44)

Geometry and Elements stay two modes; both draw on one edge-based grid.

- **Grid.** Tiles are cells; walls are edges. Click or drag along an edge to set or clear a wall; a wall segment is one tile edge. The border is drawn from the size and cannot be edited. Floors as today; a tile may change floor (stairs / ramp tile attribute, as the Erebus "connection" idea). **Call:** the tool set is *Wall* (draw, drag along a line, Shift to erase), *Tile* (set a tile type: floor, black, start, stairs), *Element* (place an element type on a tile or edge), *Select* (move, copy, paste, rotate, delete a rectangle). Same shortcuts as the existing editors plus Erebus's undo / redo.
- **Placing and the inspector.** Click a type in the palette then a tile or an edge. Selecting a placed element opens the **docked inspector** (D34) with its attributes by D61. A Smiley (2027) shows a three-way choice (sad, neutral, happy faces with the words); a letter victim (2026) shows its letter. A Cognitive target shows the five rings (click a ring to cycle the colour), the state read from them, and the **generator** (CMS code, D44): Harmed, Stable, Unharmed, Fake, plus Regenerate.
- **Generator (D44).** Reused from the CMS and rewritten as a pure function (the ring drawing is the CMS's `cognitive_target.js`), `ring_pattern(state, rng)`: for Harmed, Stable, Unharmed pick five colours uniformly at random among the sequences whose values sum to 2, 1 or 0; for Fake pick uniformly among sequences whose sum is none of those (the sum range is -10 to 10). A pattern that equals the previous one is redrawn once. **Call:** the random source is the browser's; the pattern is stored, so a map file never changes on reload. Python holds the same ring-to-state function (`rings_state`) so the server reads the state of an imported file the same way; both are tested on one fixture of all 3,125 patterns.
- **Live overlay.** As M1 describes, for the types that declare `tile_kind`: floating tiles hatched and labelled, counts, unreachable tiles crossed out.
- **Checks** (Must fix / To do / Note, as S3): the start tile, unreachable tiles, a victim on an edge that faces a black / blue / red tile, a stair, a ramp or a speed bump tile (rule 4.4.6.1), a Cognitive target whose rings do not give its state (cannot happen through the inspector; imports), a victim on a wall that does not exist (an edge with no wall), the rules line "N inputs are not set up yet" only when a rule set is attached. **Call:** the victim-on-edge rule becomes a Must fix because the rules forbid it.
- **Without a rule set.** Same builder, standard palette, victim points not shown (no graph), checks that need no rules stay.

### Line builder: elements and a tile editor (D46, D67, D68)

- **Same approach as Maze** for elements: the palette is the rule set's types (or the standard set), placed on tiles, attributes in the docked inspector.
- **The tile set.** A map's tile set is a list of **tile designs**. A design is `{ id, name, size_mm: 300, drawing, attrs }`.
  - **Shipped designs:** the committee's tiles (today's `static/images/rescue/line/tiles/`) are the *standard tile set*: image designs, read only, with the attributes they carry today (`tileType.gaps`, `.intersections`, `.seesaw`, ...), which the build maps onto the rule set's attributes by type id. **Call:** attributes of a shipped design are copied, not recomputed.
  - **Own designs:** a **tile editor** page (or a dialog) with a drawing area like a paint program on a 300 mm tile: pen (line width 10 to 20 mm, default 15 as the rules' track), straight line, arc, polyline, eraser, grid snap (10 mm), mirror, rotate (90 degrees), undo and redo, fill-free (black on white only; **call:** two colours, the rules say black line on white). The drawing is stored as strokes (`{kind, width, points}`), rendered to the tile image in the builder and in the PNG export; it is never a bitmap upload.
  - **Attributes on a design** are the rule set's element types whose place is `tile` and whose kind is a count or a flag (today gap, intersection, speed bump, ramp, seesaw, obstacle): the editor lists them with a number or a tick each. A rule set that adds a tile-level element adds a line to the editor, with no code change. Without a rule set the standard set's attributes apply.
  - **Where tile sets live. Call (open question 3):** the designs a map uses are **embedded in the map's file**, so a file is self-contained and a public map takes its tile editor with it; inside a tournament a stage keeps **its own library** of designs the maps of that stage share (`RescueTileDesign`, per stage, copied into a map's file when placed). A map with locked runs keeps what it embeds.
- **The evacuation zone with walls (D46).** The Line map's zone is a set of tiles as today (entrance, exit, lack-of-progress index); on top, the **same edge-wall tool** draws walls on the zone's edges, as in Maze. **Call (open question 4), replaced by D80:** walls are allowed on any edge of a Line map; the zone is just walls. The live / dead victim counts stay numbers (positions are not placed), as today.

### Erebus features: in and out (D65)

The Erebus World Editor (robocup-junior/erebus-world-editor, Vue 3, TypeScript, Vite, AGPL-3.0-or-later) is a Simulation editor; its Maze-like model (cells on a lattice, rooms, passages, a connection check) is the template for the Maze builder. **Call**, what we take:

| Takes | Leaves |
|---|---|
| Edge-based walls, border implied, wall drawing by drag | Simulation rooms 1 to 5, the room 4 creator, OpenCV room reading |
| Tool rail and a docked panel; undo, redo, copy, paste, rotate, delete a selection; keyboard shortcuts | `.wbt` export for Webots, rules by year |
| The **cognitive target rings component**, and checks (reachability from the start, victim placement) | Twelve languages (the scoreboard has its own texts) |
| A guide / tour of the editor ("how it works") | Its map JSON as our format (ours is D38) |

The code is **written in the scoreboard's own stack** (the existing editors' vanilla JS modules and templates, no Vue, no build step), against its design tokens; no Erebus code is copied. **Licence (deferred by the user's decision):** the Erebus editor is AGPL-3.0-or-later; this repository has no `LICENSE` file at its root. Re-implementing ideas and behaviour is not copying, but if any code or asset is ever taken from Erebus, the repository's licence must be settled first. Not decided here; named so the later decision has the facts.

### Line route, path checks and the maximum score (D56 to D59)

**Rules read** (Rescue Line 2026 final, https://rescue.rcj.cloud/events/2026/Rules/RCJRescueLine2026-final.pdf; 2027 final, https://rescue.rcj.cloud/events/2027/Rules/RCJRescueLine2027-final.pdf; the text is the same): 3.6 rules 2 to 6 (green markers give the direction; straight ahead without a marker; **two markers before an intersection are a dead end: the robot turns round**; intersections have 3 or 4 branches, none in the evacuation zone); 3.9 (the line ends at the evacuation zone's entrance and begins again at its exit); 5.6 rule 1 (points per hazard when the robot has reached the next tile; 10 gap tile, 10 speed bump tile, 10 intersection or dead end, 10 ramp tile, 20 obstacle, 20 seesaw), rule 3 (5 / 3 / 1 / 0 points per tile by attempt, at a checkpoint or the goal), **rule 4 (once per intended direction through the course; no points for subsequent attempts)**, rule 5 (hazards in the evacuation zone never score).

**The route (D56).** `rescue/maps/line_route.py` (and `static/js/rescue_editor_route.js` for the live view, a twin with shared fixtures) walks the line from the start tile. Each tile design says which sides its line joins (the tile library's connection data, taken over from today's `paths` of the shipped tiles; a drawn design gets it from its strokes); an intersection design says its branches and where its green markers sit, so entering from a side gives one exit (marker, none: straight on, two: turn round). The walk ends at the goal tile or when it leaves the line. The result, stored as `route`: an ordered list of **passages** `{ "n": 0, "tile": [x,y,z], "enter": "south", "exit": "north", "elements": [{"type": "ramp", "count": 1}], "checkpoint": false, "zone": false }`. **Repeats appear as repeats** (n keeps counting), so a stretch driven back after a dead end lists its tiles again with `enter` and `exit` swapped. Stretch boundaries (checkpoints) and the evacuation zone are marks on the list, not separate structures.

**What the judge screen must do with repeated passages (D57).** One tickable row per **distinct passage direction** (tile, element, enter to exit), not per visit: the same element in the opposite direction is a second row and scores again; a repeat in the same direction is the same row and does not. Tile points per stretch (rule 3) count tiles in route order, repeats included, as the stretch's `tiles` already do. Element ids stay stable (`<type>@x,y,z#<n>` with `n` counting directions). This changes today's rows (one per visit regardless of direction); a same-direction repeat stops scoring, which is what the rules say. **Pinned by a literal test** (a dead-end out-and-back scores twice, a same-direction repeat once, a perpendicular crossing twice).

**Both directions (D93), the precise statement.** The route is one deterministic walk: a tile gives **one exit per entry point** (a design's `routes`: straight on without a marker, a marker turns left or right, a T entered by its stem has an exit only when a marker says which way), so the same passage twice means the route repeats for ever (`loop`). It **turns round only where the rules say so**: two green markers before an intersection are a dead end and the robot leaves by the point it came in by (3.6 rule 4; a design route whose exit is its entry). Nothing else reverses: a line that ends inside a tile, a marker that turns towards a missing branch, a T entered from its stem with no marker all end the walk (`left`), and no reverse is invented there. After a turn-round the robot drives the stretch behind it **again the other way**, so the route lists those tiles again with `enter` and `exit` swapped and, at an intersection it passed before, leaves by the exit the markers on its new approach give (a branch it had not taken, or straight on): a stub is walked up and back down, a loop is driven round one way to a dead end and back round the other. **Scoring** (5.6 rule 4, "once per intended direction") dedupes per **tile, element and enter side to exit side**: the way back is a new direction and scores again, a repeat in the same direction does not, and a tile entered the same way but left by another exit (a T taken west to north, later north to east) is two directions. Tile points per stretch (rule 3) count every passage, repeats included, and a checkpoint is reached once however often the route passes it. The path checks and the perfect run follow from the route and need no rule of their own: "dead end has no way out" holds when the walk after the turn-round never reaches a tile it had not driven before nor the zone (retracing a stretch in new directions is not a way out); the route must still end at the goal, and a route that comes back to the start tile ends there (`left`: the line begins inside it). The perfect run ticks one row per distinct direction. Pinned by `rescue/tests/test_line_route.py` (a stub and a loop, literal passage lists), `test_path_checks.py`, `test_perfect.py` (literal maxima) and two cases of the shared fixtures the browser twin must give too.

**Path checks (D58).** Pure functions in `rescue/maps/checks.py` on the stored route: Line, "the route does not reach the evacuation zone", "does not reach the exit", "tile N is not on the route", "dead end at tile N has no way out" (the turn-round leads back onto a stretch that ends), "the route loops without ending"; Maze, "no way from the start to checkpoint / victim tile N" and "no way back to the start from tile N" (the second a To do, not a Must fix, unless the rule set has an exit bonus input). Each result names its tiles, and the Checks panel's button selects them and the grid highlights them.

**Maximum score (D59).** `rescue/judge/perfect.py`: `perfect_inputs(layout, graph, definition)` returns the judge input log v2 in which every passage, element and victim is done (ticks all rows, the last round exits, nothing lacks progress, counts at their natural value), and `maximum_score(rule_set, map)` runs it through `build_values` and `evaluate`; the builder shows the number and the breakdown. The judge screen's "tick everything" must call the same function. **Calls:** a stage with a Time input counts no time; the evacuation multiplier assumes the map's live and dead victims all rescued; a Maze run takes the best case (every victim identified with its full kits, every blue tile once, the exit bonus).

### Next (round 7, open for the next session)

Two points from the organizer, not built yet.

**N1. The Maze builder does not yet have the mechanics of the current Erebus World Editor.** Studied: robocup-junior/erebus-world-editor, `src/editor/editor.ts` (3,300 lines: tools, pointer handling, selection, problems, tour), `src/lib/keys.ts`, `src/lang/en.json` (tool hints). What it has, and what ours (B1: tools Wall, Tile, Element, Select; one undo stack; keyboard arm-and-Enter; guide) lacks. **Call:** the cut below is mine; the organizer picks.

| Erebus has | Ours today | Gap |
|---|---|---|
| **Tool rail with keys** S select, H hand (pan), X shape, M room, P passage, L line, A curve, E eraser, F floor, O obstacle, V victim; each tool shows a hint line ("Drag to draw walls, round corners as you go; Shift for one straight line") | Wall, Tile, Element, Select, a hint line | A **Hand** tool, and per-tool single-key shortcuts for all tools; hints that change with the selection |
| **Pan, zoom in/out, fit** (zoomIn, zoomOut, fit) | Fixed grid size | Zoom and pan, fit to window |
| **Wall tool draws lines**: drag a line, corners follow as you go, Shift for one straight line; walls are lines over tile corners, not clicks on edges | Drag along edges, Shift erases | A line mode: Shift = one straight run (today Shift = erase); a corner-following drag |
| **Eraser tool** removes a wall, victim or floor under the pointer, a drag continues on the same kind | Shift+drag and click on a wall | A real eraser tool that also removes elements and tile kinds |
| **Shape tool**: take tiles out of the map or back (non-rectangular maps), add or delete a row or column at the border | Width / length number fields | Outline editing, add or delete a row or column where you point |
| **Floor tool**: paint a tile kind (black, checkpoint, ...) by clicking, again to take it off | Tile tool sets one kind | Painting a kind over several tiles by drag; the active kind shown in the hint |
| **Victim tool**: click near a wall, the victim lands where you click and **can be dragged along its wall** (offset), turned with a **rotation dial**, kinds in rows (real and fake), rings with a colour picker | Element tool puts it on the nearest edge; rotation and offset are not stored | Position along the wall (offset) and rotation as element attributes, a dial, the colour picker for rings |
| **Select region**: drag a rectangle, then **move, copy, cut, paste, duplicate, nudge, delete** (Ctrl+C / X / V, Delete, Esc) together with walls, floors and victims | Select tool moves a block with Alt+Arrow; copy and paste exist, no mouse drag-move | Mouse drag-move of a selection; cut; duplicate; nudge with arrows; the same keys |
| **Hover highlight** (hoverAt, drawPointed): the thing the click will act on is outlined before the click | None | Hover outline for the target of the current tool |
| **Problems**: a list, each with show, **fix** and **fix all**; bad victims are drawn marked on the map; a dialog on leaving with unsaved work | Checks card with highlight buttons | A Fix action per problem where there is an obvious one (remove a victim with no wall) and Fix all; marks drawn on the map for bad elements; a leave warning |
| **Autosave and restore** of the work in the browser, New, Open, Download, Save JSON | Save map, Export, Import | A kept draft in the browser (D54 asks for it in the public builder) |
| **Linear overlay**: floating walls and pockets, with the reason (`linearNoStart`, `linearUnreached`) | Hatching and the word; counts | Say why a tile floats (which wall chain is not joined), draw floating wall chains |
| **Score line** (map score under the rules of the year) | The M2 maximum-score card | Parity: shown while editing, as it is |
| **Guide with chapters and tasks** that watch what you do | A short guide | Chapters and task checks (optional) |
| Status / small-screen notice, 12 languages, PNG export | PNG export | Out (languages) or already there |

Not in scope for us: rooms 1 to 4 and passages, the room 4 creator, obstacles with shapes and icons (Simulation), rules by year, `.wbt`.

**N2. The map's time field goes.** The time limit comes from the rule set (the rule graph's Time input `limit`), and only the judge screen shows it. Remove it from the map editors, the map model and the map format (`duration` in `rcj-rescue-map` v1, `RescueMap.duration_seconds`, the forms, the JSON export/import, the old editors' field). **Impact to settle first:** `RescueRun.length` (what a run holds its field, team and judge for) falls back to the map's duration when a run has no round (rescue/models.py `length`); with the field gone that fallback becomes the default 8 minutes (`DEFAULT_LENGTH`) or the rule graph's limit; the round's "Run length" stays the one source for the schedule. Folded into `0001_initial` (drop the column); the demo database needs a one-off `ALTER TABLE rescue_rescuemap DROP COLUMN duration_seconds`.

### Public map builders (`/service/`) (D48, D71; Shape 23)

- **`/service/`** lists: *Rescue Line map builder*, *Rescue Maze map builder* (ours, no login, no rule set) and a link to the **Erebus World Editor** (https://world.erebus.rcj.cloud/) for Simulation worlds (must-haves 1, 7). Nothing is stored on the server (must-have 2): the map lives in the browser; **Export** downloads `rcj-rescue-map` JSON, **Import** reads it. **Call:** the browser also keeps the map in `localStorage` ("your last map, in this browser only"), with a leave warning while a change is not exported, as D29 said.
- **No rule set.** The standard palette (D71); no points, no "inputs not set up" line.
- **A page, not a copy of the tournament builder.** The tournament editors and the public page run **the same builder code** on the map model; they differ only in how the model is loaded and saved (server form POST of the file vs the browser) and which environment object (rule set types, or the standard set) is handed in.
- **Maps from `/service/` into a tournament:** a stage's Maps page imports the file (a login is needed there); the links to inputs fill in from the stage's rule set by type id, anything unknown stays "not linked" (D51).

### Data and code (a sketch)

- `rescue/maps/format.py` (read, validate, canonicalize, export: the Python twin of the browser model); `static/js/rescue_map_model.js`, `rescue_map_edges.js` (grid and walls), `rescue_map_inspector.js`, `rescue_cognitive_rings.js`, `rescue_tile_editor.js`. Shared **fixtures** (maps written both ways, the 3,125 ring patterns) so Python and JavaScript agree.
- `RescueMap.definition` holds the `rcj-rescue-map` document; no CMS keys. The CMS normalizers (`normalize_line_map_definition`, `normalize_maze_map_definition`), `RESCUE_MAZE_VICTIM_*` (PHI, PSI, OMEGA and the legacy letters), the CMS import forms and the CMS export view are removed. The old judge adapters (until S12) read the new model through a small accessor layer; they are deleted at the cutover anyway.
- `rescue/rules/layout/element_types.py`: the starter types get `attributes` and `flags`; the starter of Maze 2026 keeps `phi`, `psi`, `omega` (now carrying their `state` as data, no code names them); the starter of Maze 2027 has `smiley` and `cognitive`; the values are `{type: "smiley"}` / `{type: "other"}` and the state is a **map** field (S2 already reads `state` from the element). The bundled library gets **Rescue Maze 2027** (same graph, year 2027, its own layout). The builder's tile-kind attribute is declared by the victim types only for rule sets whose victims list has a `tile` field.
- Folded into the initial migrations: stage-level tile designs (`RescueTileDesign`), and nothing for maps (JSON).

## Round 8: one editor core, an element library, drawn Line tiles

Decisions of the organizer (round 8), settled with the main session. **Calls** are mine. Items marked **proposal** wait for the organizer's confirmation and are not built until then. **Round 8 replaces what it contradicts in rounds 1 to 7; the list is under "What round 8 replaces".** Kept from before: once per direction (D57), our own JSON format (D38), no CMS import or export, maps without a rule set (D71), the PDF of cognitive targets (D53), the maximum score as a perfect run (D59), the browser keeps the public map (D54), the licence deferral.

### What round 8 replaces

| Earlier | Replaced by |
|---|---|
| D3, D25, D40, D42, D47 (element types are rule-set data; a standard set without a rule set; types carry attributes defined by the rule set) | **D60, D61, D62:** types live in a **site element library**, **tournaments hold copies**, **every map file embeds the types it uses**; the rule set only provides the inputs to link to |
| D31 and `scoring_part` (element types are part of the rule version) | **D69:** the score-affecting part of a type is part of the **map**, which is locked once runs are judged; the rule version hashes the graph and the layout's inputs and controls only |
| S4b "Elements" tab of the Judge screen designer | The element library pages (D60); the Judge screen tab keeps Pages and Templates |
| D41 (linear / floating is an attribute a type declares) | **D64:** the linked input's `tile` field is computed from the map (M1); no type "declares" it |
| D42 flags (`virtual_wall`, `no_entry`) | **D63:** effect checkboxes |
| D43 (Rescue Maze 2027 as a second bundled set, 2026 letters as rule-set types) | **R8-1 (proposal):** one bundled Maze set; letters and smileys are library types in groups |
| D45 (tile design = drawing plus counted attributes by type id), T1/T2 attrs | **D67, D68:** drawn shapes, edge points, **per-tile rule-set links** |
| D49, N1 (the Erebus cut) | **D65:** the Erebus mechanics are taken, all of them, in one core for Maze and Line |
| Maze `tiles[].stairs_to` | **D66:** Floor change is a built-in element |
| N2 (the map's time) | **D72:** done in round 8 |

### Decisions

| # | Decision | Why |
|---|---|---|
| D60 | **A site element library** (admin side, like the tile library; site admins edit). **Tournaments get copies**, editable by whoever may configure the league. **Every map file embeds the types it uses.** The rule set provides the inputs to link to and nothing else | One place to maintain the committee's types; a tournament can change its own; a file is self-contained |
| D61 | **An element type has:** a name; an optional icon; a **placement**; an optional **link** to a rule-set input (pick list); **effect** checkboxes; **hand fields** | The organizer's list |
| D62 | **Placement** is one of: **icon** in the tile's middle; **fill** (the whole tile in a colour); **wall** (one of the four walls of a tile, the direction stored; a check problem when there is no wall there); **corner** (one of the four corners of a tile) | Erebus puts victims on walls and the floor kinds on tiles; corners hold Line markers and tokens |
| D63 | **Effects are checkboxes read by the algorithms, never type names.** First two: **Robot may not enter (counts as walled all round)** (the Black tile is a library type with a black fill and this box; M1 reads it) and **Ends a stretch** (a Line checkpoint: the route cuts a stretch there). More are added as data of the effect registry, not by name | "Effects are read, names are not" |
| D64 | **Fields.** The linked input's map-side fields appear automatically (victims: type Smiley / Cognitive, state; `tile` is computed, read only), plus **hand fields** (text, number, yes/no, choice list), optional "Show on the map" label; kept in the map and the export; they never score | One form per type; extra information without code |
| D65 | **One editor core for Maze and Line:** tiles with a border, several floors, straight full-tile walls, element placement, the same tools and panels. Maze draws walls anywhere; **Line** too (D80) and adds the tile layer. **Erebus World Editor mechanics taken, all of them** (list below). **Out:** rooms, curved walls, subdividing a tile, heights, victim offset along the wall. 2D layout only | Round 8 |
| D66 | **Floor change is a built-in element** that cannot be deleted (like Start), with a **target floor**; the same x, y on the target floor is linked automatically (stored once on the source floor; the partner is derived and shown). The Maze linear / floating algorithm and the Line route follow it. **Ramp or stairs for scoring is a separate user-created type** | Geometry and scoring are different things |
| D67 | **Line tiles are shapes, not pixels:** pen / polyline, straight line, arc, filled area, each with a colour and a width. The editor knows every line end and the **edge points** that connect inside the tile. Colours are only the picture | The route needs the line ends |
| D68 | **The rule-set link is per tile** (a pick list of inputs, several allowed: intersection, gap, ...), checked against the stage's rule set when a tile set is used (T1 behaviour kept: unavailable = cleared with the note, public builder = no check). **Lines may leave an edge anywhere; neighbours must meet at the same point** (a check). **Start and end tiles have exactly one connection** (round 9: a role tile need not look different, D94); every other tile's line ends must reach an edge. **Placed tiles rotate in 90 degree steps and can be mirrored;** the points turn with them and the neighbour check uses the turned points. **Printed on the tile** (gap, intersection, dead end, green markers) = the tile design and its links; **physical objects on top** (speed bump, obstacle, ramp, seesaw, checkpoint) = elements | Round 8 |
| D69 | **Where the score-affecting part lives.** It lives in the **map file** (the embedded types: link, effects, fixed values). A map with judged runs is locked (D15: geometry, elements and its types). The rule version no longer hashes element types | See R8-2 and R8-3 |
| D70 | **Cognitive targets:** the five rings are stored; **the state is always calculated from them** (the rules' sum rule, as `rescue/maps/rings.py`). The generator draws rings for harmed, stable, unharmed or fake, and pressing again draws another; rings can be set by hand (click a ring, pick its colour, as in Erebus). Rings that match no state are a check problem (Fake is a deliberate state: the sum matches none of the three, and the check accepts it only when the target is marked Fake). Reused from the CMS (MIT, credited), restyled | Rule 4.4.6 (2027) / 3.6 (2026) |
| D71 | **The public builder:** the site library's types read-only, plus **types the user creates in the browser**, which go into the exported file (and so import into a tournament by id) | No server storage (D48) |
| D72 | **The map's time field is removed** (N2): from the editors, the form, `RescueMap.duration_seconds` and the map format. A run without a round holds its field for the **rule graph's Time limit**, else the 8 minute default (`RescueRun.length`; the 10 minute floor stays). The round's "Run length" stays the schedule's one source | The limit is a rule (D9) |
| D73 | **Which Line tiles a map uses:** from the **site tile library** (T1; tagged for rule sets, still) or tiles drawn in the map's own **tile set**, embedded in the file. The tile library's `attrs` counts become the per-tile links of D68 | Same library, new content |
| D74 | **Re-scoring judged runs on purpose** (organizer), to correct a rules mistake. A host may choose **"Re-score judged runs"** for a stage or for selected runs: the runs are scored again with the **current rule version and the current types**. For a **locked map** the types come from the map, so this takes an explicit step, **"Update this map's types too, for re-scoring"**, with the diff (the map stays locked for geometry and elements). It **asks first** and shows **how many runs and teams change, with old to new totals**. **Signed runs keep their signatures** and are marked **"re-scored after signing"**, with a **reason the host must type**. **Every change goes into the audit trail** (who, when, reason, old and new score). It is built on the existing re-score path (`rescue/rules/rescore.py`, R1), not a second one | A rules mistake must be fixable after judging, openly |
| D75 | **Element type form** (organizer, round 8 follow-up): **colour** = the predefined swatches **plus a custom colour picker** (any colour); **icon upload**: the user may upload an own icon (SVG or PNG), validated by type and size (a call: PNG or SVG, at most 64 KB), **an SVG is sanitised** (no scripts, event handlers, external references; only a drawing subset) or rasterised, because it is rendered on the map; the icon is stored with the type and **embedded in the exported map file** (a data value inside the type, never a link); **group** = a pick list of the existing groups with **"New group..."** to make one in place (the standard picklist, DESIGN.md) | A library that the committee and hosts can shape without code |
| D76 | **Victim state offers unharmed** (organizer): the state choice of a victim offers harmed, stable **and unharmed**. If the linked input's `state` field has no `unharmed` option, the element still records it and the rule set decides what it scores (usually 0 kits). The inspector's options come from the type's field, plus `unharmed` for a type linked to a victims list | The rules know three states |
| D77 | **Tile editor: markers and colours** (organizer): while placing a green marker a **preview shows where it will go and it snaps to the nearest line**, its side and direction following that line; the colour control is a **picker with predefined colours (black, green, silver, red, ...) plus a custom colour** | A marker that is always oriented right |
| D78 | **The shipped tile pictures become drawings** (organizer): the bundled tiles are converted to vector shapes (line, arc, polyline, intersection markers) so they are editable like drawn tiles. A picture that cannot be converted cleanly stays a picture; the conversion report names it. **Where the committee's `paths` disagree with the picture, the picture wins** (organizer): tile-41, tile-55 and exit are converted from the picture (exit as an end-role drawing with one connection). Left as pictures: seesaw (it carries a label), tile-58 (a hollow outline) and ev1 to ev3 (the zone pictures D80 removes) | One tile model |
| D79 | **Tile library bulk action** (organizer): a checkbox column and a bulk action **"Set rule sets..."** to assign rule sets to several tiles in one go (the bulk pattern of DESIGN.md) | 87 tiles one by one is too slow |
| D80 | **The evacuation zone has no tiles** (organizer): the zone is **its walls plus an entrance and an exit**. Entrance and exit are **element types** (the entrance is placed on a wall, its direction being the door edge; so they can link to a rule-set input if that scores), placed on the tiles where the line ends and begins again. A map may have a zone with **only an entrance** (the route ends at the entrance) or **no zone at all** (the route ends at the end tile). The route, the path checks and the maximum score follow: no zone, no zone checks; entrance only, the route ends there; the maximum score counts no victims or exit of a zone the map does not have **Where Line walls may go (replaces D46's rule, organizer's proposal confirmed by the main session):** Line walls may be drawn **anywhere**, as in Maze (the border is automatic); a Note check names walls that enclose nothing (no entrance inside them), so stray walls are visible. **The zone's interior is computed:** a flood from the **entrance tile**, bounded by walls and by the entrance's own **door edge**, gives the zone's tiles (call: the entrance type is placed on a wall, so its direction is the door edge the line comes through, and the flood does not cross it). **Hazards and elements on zone tiles never score** (rules 5.6 rule 5) and the zone's lack of progress counts for the multiplier (5.6 rule 8). A **Must fix check "The evacuation zone is not closed"** when the flood escapes the walls (reaches the border of the map through a gap, or the start tile); the computed zone is **tinted** on the map. With **no entrance there is no zone** and nothing is excluded. **Walls are allowed on any edge of a Line map (call).** **How it is built (calls):** entrance and exit are Line seed types (group Line common) with the effects `zone_entrance` and `zone_exit`, both placed on a wall. (D105 supersedes where the entrance sits:) the entrance sits on the tile **before** the zone, its wall facing the gap the line comes in by; the exit sits on the tile where the line begins again, **outside** the zone, and its wall (facing the zone) is the door out; the flood crosses neither door, so a closed zone has exactly two. Zone cells need **no tile** (an entrance or exit may be placed on a cell with none). The route ends when a passage leads into a zone cell (the passage keeps `zone`); with an exit it restarts on the exit tile, entered by the route that comes in by the exit's door side, else by the first route in side order north, east, south, west. **`start2`, the `zone` design flag and the zone tile pictures are gone from the format** (`goal`/role `end` stay for the end tile); `path` is worked out from the route on every read, never stored. Checks: Must fix: exit without entrance, two entrances, two exits, the zone not closed (the flood reaches the start tile, a tile of the route, the exit tile or the tile outside the entrance), the route does not reach the zone, the exit or the end tile (the end tile only when there is no entrance or an exit); Note: an entrance with no wall anywhere, and walls that border no zone cell. Maximum score: with no entrance the map's victim counts are ignored (nobody is rescued, no multiplier) and the zone's exit-bonus tick is not reached. | Round 8 follow-up; replaces the zone tile designs of D46 and D68 where they conflict |
| D81 | **Builder palette and tools** (organizer, round 9; replaces the "Add a type..." step of D65/D66): every element type available to the map is **already in the palette**, grouped by the type's group; there is no add-type step. The **Fill tool is removed** (nothing covers a whole field; D62's fill placement stays for types such as the black tile, which the Element tool places). |
| D82 | **Builder layout** (organizer, round 9; replaces the size panel of D65): the **right-hand panel that adds a floor, row or column on each side is removed**; the Shape tool covers rows and columns. **Floors are a compact numbered switcher on the left (1, 2, 3, + add)**, no input bar. The header's width/length/floors number inputs next to the map name are gone. |
| D83 | **Header** (organizer, round 9; "the league type with the standard thing" read by the main session as the league / rule-set line): the header holds the **map name** and one clean line saying **what the map is for**: the league type and the rule set whose element types the palette comes from ("Rescue Maze, standard" / "Rescue Maze 2026"). Call: the league type stays a read-only chip when the stage fixes it. |
| D84 | **No Finish button** (organizer, round 9; replaces the *Finished* checkbox and its use in D58/D65): a map becomes **ready to be scored only after the on-field check** (walk every tile and confirm it matches the real field). That check is the **Check course** page (D95). |
| D85 | **Element info pop-ups instead of a docked panel** (organizer, round 9; replaces D34 for the builders): the right-hand inspector no longer scrolls away; clicking a placed element (a victim, say) opens a **small info card next to it, draggable**, closed by its small x or by clicking outside the map (which closes all). **Several cards may be open at once** to compare. The card shows the same attributes and actions the docked inspector showed. Call: the card of a deleted element closes. |
| D86 | **Element roles** (organizer, round 9): an element type may carry a **predefined role**, set by the type, never by name. The algorithms read the role. **Maze: Start becomes an element** on the same level as the black tile (a floor element, placement fill) with the role `start`, so the route algorithm (`maze_linear`, reachability) starts there; the map's `startTile` field goes. Line has no element roles (tiles carry start and end, D88). |
| D87 | **Icon upload form** (organizer, round 9; replaces the big preview box of D75): a small thumbnail with **Change** and **Remove**; the size/type hint is plain form-text, not prominent. |
| D88 | **Colour preview** (organizer, round 9): while choosing a type's colour the form shows a **live preview of the element placed on an example tile** in that colour. |
| D89 | **Line tile roles: start, end, evacuation entrance, evacuation exit** (organizer, round 9; replaces D80's "entrance and exit are element types"; **the entrance and exit part is replaced again by D101**, start and end stay tile roles): entrance and exit are **tile roles like start and end**; the zone is still its walls plus those two tiles (D80's flood-fill from the entrance, closed-zone check and "no entrance, no zone" stay). A role is a property of the tile design; the route, zone and checks read it. The rule-set link of D80 ("so they can link to an input") goes: nothing scores on a role. |
| D90 | **Fewer shipped Line tiles** (organizer, round 9): the **seesaw tile is removed** (the seesaw is an element placed on a straight line) and so are **ev1 to ev3** (the zone is its walls). The bundled **exit** tile gets the role **end** (it is the finish tile of the course: its red bar and black line end the route; call: not the evacuation exit, which is a separate role with no shipped tile); the bundled start tile gets the role **start**. Both flagged as a reading in the PR for the organizer to correct. |
| D91 | **Bundled tiles have a stable id and a version** (organizer, round 9; replaces name-matching in D78): each bundled tile in the shipped file carries `id` (never changes) and `version`. Names are editable and nothing looks a tile up by name. "Load the bundled tiles" again says **"already loaded"** when nothing changed; when the app ships a newer version of a tile only the **new and newer** ones are added or updated. **An edited tile** (the user changed any field since it was loaded) **is never overwritten**; the load reports it as "kept, edited by you" with the shipped version number so a later load can still tell. |
| D92 | **Export a tile set per rule set** (organizer, round 9): from the tile library, with the rule-set filter, **export the tiles a rule set uses as a PDF** for printing (each tile drawn to scale, with its name; same reader as the cognitive-target PDF). |
| D93 | **Line route in both directions** (organizer, round 9; replaces D56/D57's one-way route where they conflict): a path may be **driven in the opposite direction where the intersections allow it**, and a stretch travelled in a **new direction can be scored again** (D57's once per direction stands: tile, element, enter side to exit side). The route, the path checks and the perfect-run maximum score follow; tests use a small map that goes back along a stretch. **Call:** the walk already reverses at a dead end and drives every stretch behind it the other way, so D93 adds no new walk rule; "Both directions (D93)" in the Line route section states it precisely and the tests pin it. |
| D94 | **Tile-55 is the Line start tile, as converted** (organizer, round 9): the bundled start tile is the picture converted to a drawing with the role start and **no added mark** (the green square of the first reading is gone); a role tile no longer has to carry a coloured shape (the check "must look different" is removed; the builders show the role). The bundled `exit` tile is the course's end role (confirmed). |
| D95 | **A map becomes Ready through the Check course page** (organizer, round 10; replaces the note in D84 that ready would come from the judge screen). The page's checklist is **saved on the server per map** (`RescueMap.course_check`: for each ticked tile, who and when), so two people can check together and a reload keeps it; a tick is one JSON request, the page ticks at once and asks the server again when the window gets focus back. The tiles are the map's real ones: a Line map's placed tiles, every square of a Maze map except holes. When **every tile is ticked and the map's checks list no Must fix**, a primary **Mark ready** button appears; the server checks both again and sets `is_finished` (the maps list's Ready/Draft pill, the todo "Runs need a finished map" and the scoresheet PDF read it, unchanged). **Back to draft** on a ready map keeps the ticks. **Any edit makes the map a Draft again and clears the ticks**, in one place: `RescueMap.save` compares the stored `definition` (builder save, import); a Duplicate or Save As copy starts as a Draft with no ticks; the builders say so beside Save map when the stored map was checked. A JSON import ignores the file's `finished`. A map with started runs is locked, so no edit happens. **Calls:** Mark ready is a button, not automatic on the last tick, so the last tick can still be undone; the old per-tab **Flag** mode is gone (a tile that is wrong is fixed in the builder, which clears the check); the page's Reset check unticks every tile for everyone; Mark ready and Back to draft refuse nothing on a locked map; the document's own `finished` key is always written false and is not read (the row's state is the truth, the export writes it). |
| D96 | **Floor switcher** (organizer, round 10; replaces the switcher of D82): compact numbered tabs (1, 2, 3) with a clear **+ floor** button and a **remove floor** action; removing a floor that has content (tiles with elements, walls, holes) asks for confirmation naming what goes. |
| D97 | **The Maze builder's left sidebar is fixed** (organizer, round 10): it does not float, scroll or move with panning; it is a fixed side panel like the app's others. |
| D98 | **The editor canvas has a clear frame** (organizer, round 10): a stronger border and a background that sets the canvas apart from the page. |
| D99 | **Adding a row or column never moves the view** (organizer, round 10): with the Shape tool, the pan and zoom stay exactly as they are; only the new row or column appears (rows/columns added at the west or north edge shift the map's coordinates, not the picture). |
| D100 | **Drawn lines are easy to change** (organizer, round 10; Line tile editor): the **width** of a line that is already drawn is changed in one step, and a **select tool for lines** picks one drawn line or several and changes their **colour and width** afterwards. |
| D101 | **Evacuation zone entrance and exit are element types on a tile edge** (organizer, round 10, the user's **final call**; **replaces D89's tile roles for entrance and exit**, and returns to D80's element types). Note: this is the **third design for these two** (D46's walls only, D80's element types, D89's tile roles); this one is final. Element types get a placement option **"on a tile edge"**; the entrance and exit are element types placed on a tile edge, their **effect** ("evacuation zone entrance" / "evacuation zone exit") set **on the element type**; the zone and route logic read the effect, never a name. **Start and end stay tile roles** (D89's start/end part, D94 stand). The zone is still the flood from the entrance (D80). **How it is built (calls):** (1) **One placement concept:** the stored placement key stays `wall`; its label becomes **"On a tile edge"** for both leagues (a Maze victim sits on the wall of an edge, a Line door on the edge: the same stored `wall` side), no second `edge` key. (2) The effects `zone_entrance` and `zone_exit` are registry entries (`rescue/elements/schema.py` `EFFECTS`) with a **scope** (`EFFECT_SCOPE`, `ROLE_SCOPE`: the leagues and placements each is valid for; here Line and `wall` only), which `validate_type` enforces (a type of no league is refused too: it could land on a Maze map) and which D102's form derives its options from. (3) The library's Line common group gets the two seed types back (`zone_entrance` "IN", `zone_exit` "OUT"); `rescue/maps/line_zone.py` reads them by effect, as D80 describes: the entrance's edge is the door, the zone is the flood from the entrance tile stopped by walls, holes, the entrance's door and the exit's door, no entrance is no zone, an entrance alone ends the run there, the exit tile restarts the route (entered by the route that comes in by the exit's door side, else the first route in side order); the entrance and exit need no placed tile under them. (4) The Must fixes of D80 return: exit without entrance, two entrances, two exits, the zone not closed. (5) The tile roles `zone_entrance` and `zone_exit` leave the tile design (`RescueTileDesign.Role`, the format's design `role`, the tile editor's role buttons): a design's role is normal, start or end (the library migration folds into `0001_initial`). |
| D102 | **The element type editor offers only options that take effect for the league** (organizer, round 10): a Line type does not offer the Maze target-ring options; a Maze type does not offer Line-only ones. What is offered is **derived** from what each league's builder, algorithms and rule set read (a registry each reader declares itself in), not a hand-kept list. |
| D103 | **Design review of the element type editor** (organizer, round 10): the `ui-ux-designer` agent critiques the new-type and edit pages (screenshots from the demo); the agreed changes are applied and the report lists what was applied and what was not, and why. |
| D104 | **Line: Standard or Entry, chosen in the map builder** (organizer, round 10): the Line builder gets the same **Standard / Entry** choice as the Maze builder, stored on the map as `league_type` (both leagues' documents carry it; default `standard`; a map minted in a stage whose league is a Line Entry (or Maze Entry) league starts as `entry`, the author can change it). **Entry (Rescue Line Entry 2026, 3.7.1: "the black line will end at the entrance of the evacuation zone"; 3.7.3 the silver strip marks the entrance only, there is no exit strip; 5.6.9 the exit is a 5-point bonus of the robot leaving the zone, with no line):** the run ends in the zone, so the route runs to the entrance and **never restarts**: a zone exit placed on an Entry map is inert and a **Must fix** ("An Entry map has no zone exit"), as a Maze Entry map's refused elements are a Must fix (the map says one thing, the league another); the tiles after it are then loose tiles and a To do ("tile off the route") as for any Line map. A **Standard** map keeps D80: entrance and exit, the route restarts at the exit and goes on to the end tile. The maximum score (perfect run) reads the route, so an Entry map's perfect run ends at the zone (its zone points, victims and the exit tick, stay as the rule set gives them); the path checks and the browser twin (`rescue_editor_route.js`) follow `league_type`. **Sources:** the 2026 Entry text read is the *draft* of 2026-05-03 (`RCJRescueLineEntry2026-draft1.pdf`: the final PDF URL returned the site's start page) and no 2027 Entry edition was found; the Standard texts (2026 and 2027 final, 3.9.2, 3.9.5) have the line begin again at the exit and an exit strip, which is the difference. The Entry restrictions on the map's other elements (no intersections, seesaw, dead ends, green markers) are not checked yet. |
| D105 | **Line zone markers sit before the zone** (organizer, round 11): the evacuation zone is an area inside walls with gaps for the robot, one for the entrance and one for the exit (Standard; Entry: the entrance only, D104). The entrance and the exit markers sit on the tile just *outside* the zone, their edge facing the gap; the zone is the flood from the tile across the entrance's edge, stopped by walls, holes and the two gaps. The closure check is a Must fix when the flood reaches the start, the route or a marker tile (any other gap), a Standard map with an entrance and no exit marker is a Must fix (`zone-no-exit`), and an exit whose edge does not face the zone is one (`zone-exit-away`). The route goes start, ..., entrance tile, zone, exit tile, ..., end tile; on Entry it ends at the entrance and a later end tile is just off the route (a To do). "Has an exit" is read from the map's embedded types (one with the `zone_exit` effect) and not the Entry choice; today the library's Line types are the same for the Line and Line Entry rule sets (neither rule set has an exit element, both have the `in_exit` tick), so `league_type` entry is still what removes the exit (D104). |

Calls made building D81-D85 (flagged for the organizer): **D83** the league type is a read-only chip ("Rescue Maze/Line") beside the rule set name; a map's standard/entry choice (Maze, and Line from D104) stays beside it, because it changes the checks and the stage only suggests it. **D84** only the builders lost *Finished*: the column and the document key stay, because the maps list's Ready/Draft pill, the todo "Runs need a finished map", the scoresheet PDF filter, JSON import/export and the course-check page still read them; the Check course page sets it (D95); no builder can mark a map ready. The form no longer posts the size: the row's width, length and height follow the document. **D85** cards open with the Select tool (placing with the Element tool opens none); element cards pile up, one tile or block card at a time; the card of another floor is hidden until that floor shows. D81: the public builder's "New type" stays (a visitor's own type, not the library's), and takes the `start` role on whole-tile placements only.

**Note under D86 (calls).** A role is a registry entry (`rescue/elements/schema.py` `ROLES`, declared once like the effects) read by the algorithms through `role_tiles`; it is set in the element type form (Maze types only) and needs a whole-tile placement (icon or fill). **A map has one element of each role**: placing a type with a role again **moves** it (the Start tool is the palette's Start type, there is no separate "set start" step), and a map that holds several anyway (an import, a paste) gets the Must fix "N start tiles"; the algorithms then use the first one (floor, row, column). A custom type may carry the role `start` too, and counts as the same one start. The Maze map document has no `start` field; the Line `start` stays derived from the tile roles (D89).

### Proposals waiting for the organizer

- **R8-1 (years). Reversed by the organizer on 2026-12-17: Maze 2026 and Maze 2027 stay two bundled rule sets (the same graph, their own year, name and starter layout); the text below is the superseded round 8 reading.** Agreed by the organizer, with a rename: the one bundled Maze set is called **"Rescue Maze 2026/2027"** (notes: the scoring is the same in both rules years: same point values and formulas; 2027 only changed how the exit bonus and misidentification are triggered, and letters became smileys). **Line is not renamed**: the 2027 Line rules differ (30 points for exiting the evacuation zone, an exit bonus of at least 10, the multiplier written as MAX(1.25, SLVR - EZLP)), so 2027 Line would be its own set. Drop "Rescue Maze 2027": the graph is year-neutral (verified against both rule texts), so a second set is a duplicate. Keep **one** bundled Maze set with its name ("Rescue Maze 2026"; its notes say the scoring is the same in the 2027 rules). A year is not a code concept: **library element types carry a `group` label** (per league: "Maze victims 2026" with the letter victims Φ Ψ Ω, "Maze victims 2027" with Smiley and Cognitive, "Maze common", "Line common"). The map builder's "Add type" picker and the tournament's copy step work by group. A new tournament gets copies of every group of its league; the host deletes what it does not use.
- **R8-2 (which copy scores). Agreed.** **The type embedded in the map file** is the only source of truth for scoring and for effects: judge values, linear / floating, the route and the maximum score read the map's types, never the library or the tournament copy. An embedded type carries `source` (library or tournament id) and a content hash. **"Update from library"** has two scopes: on a **tournament copy** it replaces the copy with the library's (like rule sets; maps are untouched); on a **map** it lists, per embedded type whose source changed, a diff, and replaces the embedded copy only after the host confirms; a locked map cannot be updated (duplicate it). An embedded link to an input the stage's rule set does not have is cleared in the checks with "not available with the current rule set" and scores nothing; it is never dropped from a score already given.
- **R8-3 (locks and re-scoring). Agreed, plus D74.** Nothing new is needed beyond D15, because the score-affecting part of a type is **in the map**: editing a tournament copy after runs were judged changes no judged score (only unlocked maps pick it up, only through the explicit update). The rule version hashes the graph plus the layout's `inputs` and `controls`; `element_types` leave the layout and the hash, and the layout's `inputs` entries stop listing type ids (a type names its input). The re-score guard hashes exactly that. **Audit:** edits to a tournament copy are logged in Activity like rule-set edits; the site library is unaudited like the other site libraries (the audit-scope test needs the exemption the tile library already asks for). A map update's dialog says how many unlocked maps use the type. Consequence to confirm: an input a rule change adds never reaches a locked map's elements (they keep their old link), as D14 and D24 already say for locked data.

### The element type (schema)

```jsonc
{ "id": "cognitive", "name": "Cognitive target", "group": "Maze victims 2027", "league": "maze",
  "icon": { "kind": "svg" | "text", "value": "..." },          // optional
  "placement": "icon" | "fill" | "wall" | "corner",
  "colour": "#111827",                                          // fill and icon colour
  "link": { "input": "in_victims", "values": { "type": "other" } },   // null: map-only; values: fixed field values this type gives
  "effects": { "no_entry": false, "ends_stretch": false },
  "fields": [ { "key": "name", "label": "Name", "kind": "text", "show_on_map": true },
              { "key": "rings", "label": "Rings", "kind": "rings", "rings": { "colours": {...}, "states": {...}, "other": "fake" },
                "decides": "state" } ],
  "source": "library:cognitive" | "tournament:12", "hash": "..." }
```

- **Fields** of the linked input that the **map side** fills appear automatically; a field the link's `values` fixes is hidden. **Hand fields** are the ones above (`text`, `number`, `tick`, `choice`, plus `rings` as the cognitive widget). Values go to `element.attrs`. Hand fields never reach `build_values`.
- **Validation** is one pure module (`rescue/elements/schema.py`), used by the library pages, the map format and the public builder: unknown kinds and unknown effects are kept and shown read only; a link needs `input`; a `wall` or `corner` placement needs a direction on each placed element.
- **A type with no link** is map-only (Black tile, Start-like markers). Anything a type links to that the rule set lacks stays empty with the note, no error (D71).

### The map format v2 (`rcj-rescue-map`, version 2)

Version 1 is replaced (nothing is deployed; demo maps are redrawn). Additions and changes:

```jsonc
{ "format": "rcj-rescue-map", "version": 2, "league": "maze" | "line", "name": "...", "finished": false,
  "size": { "width": 6, "length": 4, "floors": 2 },
  "holes": [ [x, y] ],                       // shape tool: tiles taken out of the map, on every floor
  "start": { "x": 0, "y": 0, "z": 0 },
  "types": [ { ...embedded element types used on this map... } ],
  "walls": [ { "x": 1, "y": 0, "z": 0, "side": "north" | "west" } ],      // as v1; the border is implicit (around the holes too)
  "elements": [ { "id": "victim@1,2,0#north", "type": "victim", "tile": [1,2,0],
                  "wall": "north" | null, "corner": "ne" | null, "attrs": { ... } } ],  // "fill" placements have neither
  "floor_changes": ...,                      // not a list: a floor change is an element of the built-in type "floor_change", attrs.to = target floor
  // Line only
  "tiles": [ { "x": 0, "y": 0, "z": 0, "design": "t12", "rotation": 0 | 90 | 180 | 270, "mirror": false } ],
  "designs": { "t12": { ...tile design: see below... } },
  "path": {...}, "victims": {...}, "route": {...} }      // as v1; `route` worked out on every read
```

- **No `duration`** (D72).
- **Embedded types** are what a read uses; a file with an element whose type is missing from `types` is refused (a plain sentence), except in the public builder's own working copy.
- **Built-in types** `start`, `floor_change` are always present and cannot be deleted; `black` and the rest come from the library.
- **Maze `tiles`** list is gone: floor changes are elements.
- **The tile design** (Line): `{ id, name, kind: "drawing" | "picture", role: "normal" | "start" | "end", shapes: [ { kind: "pen" | "polyline" | "line" | "arc" | "area", colour, width, points } ], edges: [ { side, at } ] (derived from the shapes on save: where a line crosses an edge, `at` in mm along the side), links: [ { input, count } ], source }`. Shapes are in tile millimetres (300 x 300).

### The Erebus mechanics (D65)

All of: **hand tool, zoom, pan, fit**; **a shortcut key per tool** (S select, H hand, X shape, L wall line, E eraser, F fill, V element, T tile, R rotate, ...; shown on the buttons and in the guide); the **wall line tool** (drag; **Shift = one straight run**); an **eraser** for walls, elements and fills; the **shape tool** (non-rectangular maps: take tiles out or back; add or remove a row or column at the border); **painting tile fills by dragging**; a **rotation dial** for elements on a wall or corner; **region select** with drag-move, cut, copy, paste, duplicate and nudge; a **hover outline** of what a click acts on; **per-problem Fix and Fix all** with **bad elements marked on the map**; an **autosaved draft with a leave warning** (the browser keeps it, per map); a **"why is this tile floating?"** explanation; a **guide in chapters**. The core is `static/js/rescue_map_*.js` (shared by the Maze and Line pages and the public builder).

### Line route and tiles after round 8

The route follows **edge points**: it enters a tile at a point on an edge, leaves by the point the shapes connect it to, meets the next tile at the same point (rotation and mirror turn the points). Green markers (corner placements of a marker type, or shapes of a design) decide at an intersection (rules 3.6). Start and end tiles have exactly one connection. D57 is unchanged. Checks: a line end that reaches no edge (To do for start and end, Must fix otherwise), neighbours whose points do not meet, a tile whose rotated point has no matching neighbour point.

### Maze

Walls anywhere (full-tile edges); the border is automatic and follows the holes. Elements per D62. M1's linear / floating follows **Floor change** (a wall chain continues through a floor change at the same x, y) and **Robot may not enter** (walled on all four sides). **Maze victims** are library types (R8-1): the 2026 group has the three letters, the 2027 group has Smiley (state: harmed = sad face, neutral = stable, happy = unharmed) and Cognitive (the generator). Without a rule set (public) the same library types are placeable; their links stay empty.

## Round 12: the judge screens (Shape 32)

The organizer's answers of 2026-12-17 ([Shape 32](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/32), posts 1 to 3, and its prototypes `judge-flow.html` and `judge-screen-designer.html`). **Calls** are mine and marked. This section replaces what it contradicts above; the list is under "What round 12 replaces".

### Decisions (D106 to D117)

| # | Decision | Why |
|---|---|---|
| D106 | **A Judge screen tile on the stage** opens the stage's judge screen designer, a page of its own (breadcrumb Stage › Judge screen), next to the Rules tile. It shows to whoever sees the Rules tile (`rules.can_configure`: the Rescue committee and hosts). Its pill counts the To dos of D112 | Organizer: "a tile on the stage of the league where the rule tile is located" |
| D107 | **Each stage has its own judge screen** (`RescueJudgeScreen`: stage, layout, the template it came from and that template's hash). It survives a change of the stage's rule set: links to inputs and element types are matched again by id, the rest becomes *Not linked* | Organizer (R1): two stages on one rule set may differ |
| D108 | **The split.** What changes a score stays on the rule set, shared by every stage that uses it and versioned as today (`RescueRuleSet.layout`: how each input is entered, `inputs`, and the controls with their rules, `controls`; `version_hash` and re-scoring unchanged). The stage's judge screen holds only the presentation: which elements show on which page and where, their labels, their kind, their link, and where each control appears. Editing a control's rules in the stage's designer writes to the rule set: the inspector says "Shared by 2 stages" and saving opens the re-score dialog (D31) for every stage on it | Organizer (S1): a stage copy must not make two stages score one run differently |
| D109 | **A site library of judge screen templates** (`RescueJudgeScreenTemplate`: name, league type, year, variant, notes, layout), like the rule set library: loaded from `rescue/rules/library/rcj-judge-screen-templates.json` by name, never touching a row an admin made, edited by site admins. **A template's links are empty and the library shows no warnings.** A stage's judge screen starts from the template that matches its rule set (league type, year, variant; as `library.default_for`), else empty. Copied into a stage, every element whose link id exists in the stage's rule set (an input) or map types (an element type) is linked; the rest stay *Not linked*. When the library template changes, the stage shows "Update available · See what changed · Update"; Update replaces the presentation after a confirm. **Call:** "Save as my template" (D27's own templates) is not in this pull request | Organizer (R1, R2, S3) |
| D110 | **What a judge screen element links to.** A thing on the map links to an **element type** (Ramp, Gap, Victim…; the type itself names its input, D61); a thing not on the map (Lack of progress, Exit bonus reached, Victims in the order rescued, an organizer's new input) links to a **rule input**. The inspector's "Linked to" list has the two groups "Element types on the map" and "Rule inputs not on the map". Element types are still made in the element library, never in the designer | Organizer (R4) |
| D111 | **Elements an organizer adds**: Checkbox, Counter, Yes/No question, Instruction text. Each offers only how-entered choices that fit what it links to. Only a Yes/No question may link to nothing: it is a control (D36) and gets "When Yes/No → advance / add N to / set" rules, kept on the rule set (D108). An element that is *Not linked* still shows to the judge and fills nothing | Organizer (Q8, R3) |
| D112 | **To dos, three places.** Rule inputs on no page and not tapped on the map, and elements or map chips that are *Not linked*, are To dos in the designer's Checks, the count on the Judge screen tile, and a warning strip on the stage's Rules page ("Judge screen: 2 inputs not used, 1 element not linked → open Judge screen") | Organizer (R3) |
| D113 | **My schedule gets tabs by role.** A referee sees *Soccer matches* (today's list), a Rescue judge sees *Rescue runs* (the runs they sit on through `RunPerson`, by time, with Score / Continue / View); a person with both roles sees both tabs, a person with one sees no tab bar. A Rescue judge without a soccer referee record no longer gets "not found". There is no separate "My runs" page. Replaces C.1's run list | Organizer (R6); #296 |
| D114 | **No show at any time**, after a confirm: the run time is set to the run limit (the rule graph's Time input) and the score to 0, and the run is locked (today `set_no_show` stores time 0). Starting the clock with no team present stays possible; at the limit No show becomes the primary button (D9) | Organizer (Q7) |
| D115 | **Review, signing and locking.** On the Review page the judge corrects any scored item and the run time (mm:ss, capped at the limit); each correction is marked "corrected in review" and logged. **Corrections stop once the captain has signed;** at the field the judge may remove the captain's signature (confirm, logged) to correct, and the captain signs again. **Both the judge and the captain draw a signature** (D13 stands). The team agrees or not; **"Do not agree" needs a comment and marks the run *Disputed***, shown on the Runs page and the run page. **Submit locks the run** (`signed`, or `scored` when the captain could not sign, with the reason). Only the Rescue committee or an organizer reopens a submitted run, with a required reason written to the run's activity; reopening clears both signatures and gives the run back to the judge | Organizer (Q3, Q4, Q5, R5) |
| D116 | **One pull request, one shared base.** Line and Maze share one judge screen renderer and one set of views; only the map drawing and the panel's per-league parts differ. Simulation keeps its typed judge page (D50). The pull request ends by pointing the Runs page's Judge button at the new screens and deleting the Line and Maze judge pages of #219 | Organizer (Q9, Q10, R7, PR order) |
| D117 | **Online with a safety net; offline is Shape 38.** Every tap is an event saved to the server within a second (`PUT draft`, idempotent by sequence number) and kept in the browser's `sessionStorage`, so a reload loses nothing; the header pill says *Saved · 14:32:07* or *Not saved yet · retrying*. The score on screen is the server's (`POST preview`); the JavaScript evaluator (D12), the service worker, IndexedDB and the six-state pill (D11) move to [Shape 38](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/38) | Organizer (Q9) |
| D118 | **The screen is made of blocks.** A block is a Checkbox, Counter, Yes/No question, List or Instruction text with a label and a link (a rule input, or an element type, which names its input, D110). The UI word is **block** (soccer says "module"; we never do). Blocks come with the stage's template and are the stage's own copy ("From template …" / "Added in this stage"); the stage adds, renames, re-links and deletes them. This replaces D111's list of "elements an organizer adds" and the fixed panel sections of the page designer | Shape 32 (agreed, seq 30), must-haves 1, 2 |
| D119 | **A group is a block made of blocks**, optionally repeated per stretch (Line's Stretch = Lack of progress + Checkpoint reached; the evacuation zone shows on the last stretch only). A block sits in at most one group; a grouped block is drawn through its group. A new control's `per` follows its block's group (`round` in a repeating group, else `run`); a saved control keeps its `per` (it is part of what the rule set's version means), so a question that must change it is replaced by a new one | Shape 32 |
| D120 | **A 12-column grid per page and per device.** Pages Start, Scoring, Review; devices tablet landscape, tablet portrait, phone; each combination its own arrangement (x, y, w, h in cells; rows 12 / 18 / 28), "Copy from tablet landscape" for the others. The judge page and the designer draw from the same renderer; a missing arrangement stacks in landscape order. Targets stay 48 px (56 px on the tablet's Scoring page). Overlaps are impossible: the server refuses them (400) and the editor refuses the drop | Shape 32, must-haves 3 to 5 |
| D121 | **Locked tiles**: Start clock, Checks, Actions (No show, Advance); Scoring clock, Map, Run controls; Review list, score, signing. They move and resize within limits but cannot be removed, so no screen lacks its essentials. The page header, sync pill and banners are not tiles | Shape 32 |
| D122 | **The Conditions tab is the editor for the existing controls and rules (D36)**, drawn as a node graph in the rule graph editor's look: block answer → is Yes / is No → action (Advance, Raise to at least N, Set to N, Add N) → target (a rule input or field, "of this stretch" for a per-round one). `controls` stays on the rule set (D108): a score-affecting change versions the rule set and opens the re-score dialog as before. The browser keeps the arithmetic in `model.js`; both copies are held to one fixture (`rescue/tests/fixtures/judge_controls.json`) | Shape 32, D108 |
| D123 | **Map taps replace the chips on the Scoring map.** A map tile with one scoring row that is a yes/no tick is scored by tapping the tile: it shows a check mark, a second tap unticks, Undo names it. A tile with several rows (several elements, or one element passed in two directions, D57), or whose element carries numbers or fields (Maze blue tile visits, victims), opens a small pop-up anchored to the tile (a bottom sheet on a phone) listing each row with its check or entry (48 px targets); the tile shows a badge, ticked/total ("2/3 ✓") or the entered value. Tiles are focusable: Enter taps, Esc closes the pop-up and returns focus. This replaces the chip part of D8 and C.3; the map chips stay as the link configuration of the screen (`chips`) but are no longer drawn | User |
| D124 | **Judge page controls get smaller (user).** The main controls are 44 px (the WCAG 2.5.5 floor), not D17's 56 px; ordinary buttons 44 px; a secondary control (Remove in a list, small links) may be 40 px, never under 24 px and spaced apart (WCAG 2.5.8); map tiles and stretch dots 44 px. This replaces the sizes in D17 and the 56 px of D120. The grid's rows stay 56 px in the designer (cells, not buttons). 16 px text stays | User |
| D125 | **What the judge page no longer has (user).** *Tick everything* is gone from the judge screen: the maximum score stays in the map builder (`rescue/judge/perfect.py`, D59), but the bundle carries no `perfect` and no test ticks the page to the maximum; this replaces the judge-screen part of D59 and of Shape 32's twelfth must-have ("Tick everything equals the map's maximum"). The *History* button and its list are gone; the event log stays (Undo, Redo, sync, audit). *Undo* is smaller and *Redo* sits next to it (re-applies the last undone event as a new event, so the log stays append-only; the redo stack lives in the page and is lost on reload; a new edit clears it). Both name what they do in title and aria-label | User |
| D126 | **Judge page details (user).** Checkpoint reached (and any Yes/No question with buttons) uses icon buttons ✓ and ✕ with labels "Yes, reached" and "No, not reached"; the state is shape as well as colour. Lack of progress and other counters have smaller − and +. The clock block is a stable size (tabular digits) and *Start clock* is a ▶ button right of the time. *Try it* in the designer opens the selected page full screen as the judge sees it, with only a Close button and Esc | User |
| D127 | **The Flow tab replaces the Conditions graph (user).** The graph is a programmable flow in the rule graph editor's look. The **Run flow** is the only place that decides when a group shows and how often: a loop over the route's stretches, over the tiles the judge picks, or once, with "this stretch holds the evacuation zone" as a map fact. The Blocks tab shows "Repeats" and "Shown when" read-only with a "Select it" link into the Run flow. This replaces D119's `repeat` and `show` on a group and D111's fixed sections | User, Shape 32 |
| D128 | **A flow per group.** Nodes are sources (a Yes/No block's answer in this or another group, shown "Group › block"; map facts: tile kind, this stretch holds the zone, victims on the map, linear or floating tile; run facts: clock running, time left, round, last stretch), logic (is / is not, compare with N, and, or, not), screen actions (show, hide, enable, disable, switch group for this tile or the run, advance, go back) and score actions (set N, add N, raise to at least N, on a target with scope this stretch / this tile / the run). An action runs when any of its inputs is true. This replaces the rule list editor of D36 | User |
| D129 | **The split of D108 holds.** Score actions are compiled by the server into the rule set's `score_rules` (next to `controls`, which keeps the registry of Yes/No questions): versioned, re-score dialog, "Changes scores" pill. Screen actions and the Run flow are stored in the stage's judge screen (`flows`). The server evaluates `score_rules` from the judge log (`rescue/judge/controls.py`, cross-group sources, map and run facts); the browser mirrors it for display (`model.js`, `flow_eval.js`). One fixture holds both together | D108 |
| D130 | **Judge screen format 3** carries blocks (a *Screen button* kind scores nothing and can start hidden), groups without `repeat`/`show`, and `flows`. Versions 1 and 2 are read and upgraded in code (a v2 group's `repeat`/`show` become Run flow nodes; a control's rules become nodes of its group's flow). The bundled Line templates carry Checkpoint reached: Yes advances, No raises Lack of progress to at least 3; the zone group is shown by the map fact. The Maze templates show the blue tile visits only on blue tiles. A *Danger zone* example is not bundled | User |
| D131 | **Checks gate Save.** A Must fix (a loop with no exit, a score action in a group the Run flow never shows, a source from a group that is not on the page, an incomplete node, an action without a target) disables Save ("Fix N problems to save") and the server refuses the save. Links are deletable by touch (a ✕ at the middle of the link) | User |
| D132 | **On the judge page** a group is drawn once per stretch, once per tile or once, as the Run flow says; the stretch dots only display; *advance* shows a strip "Stretch 1 closed · Undo"; a *switch* shows a banner for the tile; *▶* hides once the clock runs. The judge pages' tile tap lists stay | User |
| D133 | **The library template editor is the same editor** in library mode (no stage, no links, no To dos, no re-score): score actions in a template are shown read-only, because score rules belong to a rule set | User |

### What round 12 replaces

| Before | Now |
|---|---|
| D1, D31 (the whole layout on the rule set version) | D107, D108: presentation per stage; `inputs` and `controls` stay on the rule set |
| D22, D26 and section B ("Judge screen tab" on the rule set page) | D106: a tile on the stage, its own page; the Pages designer of section B is otherwise kept (live preview, docked inspector D34, Not placed, Checks, Undo) |
| D27 (everybody makes templates) and section B's Templates | D109: site library only in this pull request |
| D30's "Other inputs" fallback as the only answer for an unplaced input | D112: also a To do on the tile and the Rules page |
| C.1 (a run list page) | D113: the Rescue runs tab of My schedule |
| D9's No show with no time | D114: the run limit as time |
| D111's fixed sections and the page designer's "elements" | D118 to D121: blocks, groups and a grid per page and device |
| D36's rule list editor, D119's `repeat`/`show` | D127 to D133: the flow |
| D8's and C.3's chips drawn on the map | D123: tappable map tiles |
| D17's 48/56 px targets, D59's Tick everything on the judge page | D124, D125 |
| D11, D12 and the offline table | D117: online with `sessionStorage`; the rest is Shape 38 |
| The plan's slices S4 to S8 and S12, and "folded into `0001_initial`" (A6, the plan's intro) | One pull request (D116) with one new migration in `rescue` |

Kept: the flow and its pages (C.2 to C.4), D8 (no side list repeats the map), D13 (both sign), D18 (*Checkpoint reached* No: robot moved on / run ended here), D19 (the evacuation zone in the last round), D20 (End of game before Check and sign), D21 (the server's number counts), D28 (a blocked check has no override), D36 (controls and their rules), D37 (Advance counts as showed up), D57 (one tap per passage direction), D59 (Tick everything equals the map's maximum score).

### Data (a sketch)

- `RescueJudgeScreen(stage OneToOne, layout JSON, template FK null, template_hash, updated_at)`. The layout: `{"format": "rcj-judge-screen", "version": 1, "pages": {"start": {...}, "scoring": {"sections": [...]}, "review": {...}}, "elements": [{"id", "page", "section", "kind": "checkbox" | "counter" | "yesno" | "text" | "map", "label", "link": {"input": id} | {"element_type": id} | {"control": id} | null, "enter": "checkbox" | "buttons" | "stepper" | "list"}]}`. A map region lists the element types its chips show.
- `RescueJudgeScreenTemplate(name, league_type, year, variant, notes, layout, source_hash)`, links empty.
- `RescueRuleSet.layout` keeps `inputs` and `controls`; its `pages` key (empty in every starter layout today) is dropped from the format.
- **Signatures in a table of their own:** `RunSignature(run FK, role "judge" | "captain", name, image (PNG, bytes), signed_at, agrees null, comment, cannot_sign_reason)`, one row per role per run. Not in the judge log: nothing in `rescue/` defers `RescueRun.judge_log`, so two images in it would load with every runs list, ranking and re-score, and `rescore.py` rewrites the whole log. Removing the captain's signature deletes its row (logged as an event). *Disputed* is read from the captain's row (`agrees` false).
- **What the browser may write and what only the server writes.** `log.clean()` takes the browser's log and keeps only its fixed sections (`start`, `clock`, `inputs`, `controls`, `events`), so the browser's entries go there: start checks, the clock, corrections as events. What only the server decides is written by the server, never read from a browser log: `submitted` (`{by, at}`) and `reopened` (`[{by, at, reason}]`), in a server-only section that `clean()` drops from browser input and the view merges back; the `signatures` section of the v2 log goes, replaced by the table.
- One migration, `rescue/0006_judge_screens`: the three models, schema only. **Call:** no data step: a stage without a judge screen gets one from the matching template when the designer, the tile or a judge first reads it (one function, `rescue/judge/screen.py` `for_stage`), so existing stages need nothing at deploy. `RescueRun.Status` is unchanged (*Disputed* is read from the captain's signature row, D115).

### Calls made while building (Round 12)

Decided by the builder where the agreed shape left it open; none changes a must-have.

**The screen format** (`rescue/judge/screen.py`, `rcj-judge-screen` v1; the code's docstring is the reference).
- Pages `start`, `scoring`, `review`; `pages.<page>.sections` are the regions an organizer fills, each `{id, name, show}`, `show` being `always` or `last_round` (Line: the stretch after the last checkpoint and the evacuation zone, D19). The Review page lists what was scored in the Scoring page's order, so it holds no elements of its own.
- `chips` are the kinds of tap on the Scoring page's map. A chip links to an **element type** (the type names its input) or, for what the Line tile graphics give (a gap, an intersection), to a map-entered **input** (`{"input": "in_gap"}`): the element library has no type for those.
- `elements` are what an organizer adds: `checkbox`, `counter`, `yesno`, `text`, and `list` (the victims in the order rescued). A link is `{"input", "field"?}`, `{"control"}` or `None` (*Not linked*).
- **Linking by id.** A template links nothing. Copied into a stage (and again on every read), an element or chip whose `id` names an input (`in_exit`; `in_stretches.lop` for a list's field), a control (`reached`) or an element type of the stage, and whose kind fits, is linked; a link that points at nothing the stage has is dropped. Elements linked by hand under another id are kept as long as they still point at something.
- A round field (Line's Lack of progress, `in_stretches.lop`) stands for the same field of every list whose rows are the stretches (`in_stretches` and the last stretch's list), so one element on the Scoring page covers them all. A control per round has the judge's answer for the stretch he is on: `controls.<id>["cp:1"]`; a control per run uses the row `run`. A rule of a round control that adds to a round field names each such list (the designer writes them).
- **To dos (D112)** are rule inputs the judge cannot enter anywhere (no element reaches them, no chip's type feeds them, not the clock, a derived count or the flow's tick), elements with no link (instruction text needs none) and chips with no link.
- **Not linked Yes/No:** an organizer's new Yes/No question that fills nothing becomes a control (`{"control": id}`) on the rule set, with the rules of D111. A template's Yes/No whose id names no control is *Not linked*; the inspector offers "Use as a question with rules", which makes the control.

**The designer** (`rescue/judge/designer_*.py`, `static/js/judge/designer*.js`).
- The page's script keeps the draft (the stage's screen and the rule set's controls) and its Undo history. Every change asks the server for a *preview* (`.../judge-screen/data/`, `action: preview`): the bundle drawn by the renderer, the links an id names, the To dos and the Checks. The To dos are `screen.todos`, so the tile, the Rules strip and the Checks cannot differ. Save posts the same draft; a draft the server cannot read, link or score is refused with a plain sentence and nothing is stored.
- An element offers the rule inputs that fit its kind (`screen.FITS`) and, for a Yes/No question, "Nothing: a question with rules". Element types are linked on map chips, never on elements, because a link by id is made again on every read: **Not linked** can be shown but not chosen for an element or chip whose id names something the stage has (delete the element instead).
- A new Yes/No question that fills nothing makes the control `ctl_<n>` (the element's id, so the link by id holds), per round in an *always* section of a Line scoring page, else per run. A control goes with its last element only when the rules do not own it (the starter's), no other stage's screen on the rule set shows it, and a confirm said what goes. A rule on a round field is written for each list in `Targets.rounds()`; a field the map fills (the tiles of a stretch) is not a rule target.
- **Rule versions.** `version_hash` treats a stored layout whose score-affecting part equals the starter's like no layout, and `scoring_part` leaves out a control that fills nothing, closes nothing and has no rule beyond *advance*: saving a label, an advance rule or a new question without rules makes no new version; the first stored layout of a rule set no longer does. A save that changes scores lists every stage on the rule set with its stale count and a link to its re-score page; nothing is re-scored by the save.
- Save conflict: the page carries when the screen and the rule set were last saved; a save over a newer one is 409 "Someone saved after you opened it. Reload." An archived tournament opens the designer read only and never stores the screen it makes on first read.

**The rule set side.** `starter()` gives a Line graph two controls: `reached` (*Checkpoint reached*, a visual step that scores nothing by itself: Yes advances to the next stretch, its lack of progress is final and the next stretch counts again, the stretches being summed at the end; No raises the lack of progress of that stretch to **at least 3** by default (a stretch the judge counted at 4 stays at 4), which the organizer may change in the designer to "add N" or "set N" (the organizer's decisions of 2026-12-17 and 2026-12-18); Line Entry fills the graph's own *reached* field instead) and `ended` (*The run ended here*, `closes_later`: the stretches after it earn no tiles, `values._Reader.closed`). The renderer asks "Robot moved on / The run ended here" after No when a `closes_later` control exists (D18). `pages` is gone from the rule set's layout.

**The judge log** the screens write: `start {checks: {name|team|robot: "ok"|"bad"}, reasons, advanced}`, `clock {started_ms, seconds}` (seconds set by End of game, at most the limit), `inputs`, `controls`, `events [{seq, at, label, set: {path, from, to}, review}]`. Undo appends an inverse event, so the list is the audit trail. `submitted` and `reopened` are server-only sections (`log.server_part`); signatures are `RunSignature` rows.

**The pages are JSON-driven.** `rescue/judge/bundle.py` `build(stage, run)` is the JSON of one screen: the linked screen, every judge-enterable input with its fields and limits, the controls, the run limit, "Tick everything" (`perfect`) and the map's chips with their rows (the row ids are the keys of the judge's entries). The Start, Scoring and Review pages and the designer's live preview are drawn by one JavaScript renderer from it (`static/js/judge/renderer.js`).

**The server's endpoints** (`.../runs/<run_pk>/judge/`, who: the seated judge and result staff): pages `start/`, `scoring/`, `review/`; `map.png` (the run's map for the Scoring page's background); JSON `draft/` (PUT, the whole log; accepted when its last event number is at least the stored one, so a repeat or a late request changes nothing), `preview/` (POST, the server's score and breakdown, stores nothing), `advance/` (POST; refused while a start check is not correct or the inspection gate blocks), `no-show/`, `sign/` (the judge's or the captain's signature, with the captain's answer), `unsign-captain/` (confirm, logged), `submit/` (POST; `signed` with both signatures, `scored` when the captain could not sign, locked; `reopen` is on the run page).

**The judge pages' JavaScript** (`static/js/judge/`: `model.js`, `renderer.js`, `renderer_review.js`, `map_view.js`, `map_line.js`, `map_maze.js`, `events.js`, `clock.js`, `signature_pad.js`, `app.js`; `static/css/rescue-judge.css`).
- One renderer, two modes. A designer page loads `model.js`, `renderer.js`, `renderer_review.js`, `map_view.js`, `map_line.js`, `map_maze.js`; a judge page also `events.js`, `clock.js`, `signature_pad.js`, `app.js`. In design mode every button is a look-alike span; the regions are `role="button"` with `data-sel`, one Tab stop, arrow keys between them. The layout answers to the width of the page itself (container queries), so the designer's device frames and a real tablet use the same CSS.
- An event is `{seq, at (ms, the server's clock), label, set: {path, from, to}}`; several edits that belong together (Tick everything, Yes taking back "the run ended here") are `sets: [...]`. Clock, start-check and End of game events carry `system: true` and are not undone; Undo appends an event with `undoes: <seq>`. The log is kept in `sessionStorage` under `rcj-judge-log:<run id>`; on load the copy with more events wins.
- The picture of the map is asked for as `map.png?floor=<z>`; a chip's place is a fraction of the picture (Line: the tile; Maze: tile of 40 px in 48 px steps with an 8 px wall). Chips are used when a tile is at least 96 px (Line) or 130 px (Maze) on screen (a Line map 8 tiles wide keeps its chips on a 1280 px tablet); below that the map shows one 48 px button per tile with something on it (the number still to do, or a check mark) and the selected tile's card (a bottom sheet on a phone) carries the toggles and steppers, and the map scrolls sideways inside its own box.
- A tile with several rows (a dead end passed both ways, two victims on two walls) names them: "Speed bump · direction 2", "PHI victim · north wall". A chip outside the current stretch stays tappable and says so in a toast.
- The Start page asks the two photo checks only where the league inspects; a photo that does not exist shows "No photo", blocks the run and cannot be confirmed. An inspection that is not passed but does not block is a warning (amber), not red. Below 940 px the clock card comes first on Start. A disabled button is flat and dashed, not faded. On a phone the footer (score, End of game) stays in view. The captain's view lists the last eight lines of the breakdown (the build-up to the total); Review lists the last six and folds the rest under "Every step of the rules".
- "Try 2 · 3 points per tile" is left out: the bundle carries no points, and a score is never worked out in the browser. A value a control *sets* is not shown locked either; the server's number is the one source.
- After a No on the checkpoint question the stretch asks "Robot moved on" (sets the `closes_later` control to false) or "The run ended here" (true); Yes takes that answer back. A Yes with an *advance* rule moves to the next stretch. Next stretch is off after "The run ended here".
- Review lists the chips ("On the map"), then each scoring section, then Time. A per-stretch element is one line per stretch (the last stretch only for a "last stretch" section); Edit opens the same controls as the Scoring page; every change there is logged with `review: true` and marked "Corrected in review" by path. A captain's signature closes every Edit.
- Typing the name is the typed-signature fallback: the typed text is sent as `name` with an empty `image`. The captain's minute is counted down by the page; time out only says so, it does not block the signature.
- Sending: `PUT draft` about 0.9 s after a change, one request at a time, retries after 1, 2, 4 ... 15 s; a 4xx stops sending and the pill says why. Advance, Submit and Remove the captain's signature wait for a sent draft first. The pill is patched in place, never a redraw, so a save does not break a stroke on the pad.

**Control rule order.** For one entry: the judge's entry plus every *add*, raised to the highest *at_least*, replaced by a *set* (the later wins), then clamped to the entry's limits (`rescue/judge/controls.py`). The browser mirrors it for display only (`model.js` `controlEffect` and `resolveEntry`; there is no `controls.js`). Both are held to one fixture, `rescue/tests/fixtures/judge_controls.json`, run by `rescue/tests/test_judge_controls_parity.py` (the server) and `tests/browser/test_judge_controls_parity.py` (model.js loaded into a page). Under an *at_least* rule the stepper shows the raised number and a tap moves on from it; the judge's entry becomes the shown number, so Yes afterwards gives back that entry.

**Calls made for blocks, the grid and conditions (D118 to D123).**
- **Format v2** (`rcj-judge-screen`, version 2): `blocks`, `groups`, `chips`, `layouts[page][device]` (tiles `{ref, x, y, w, h}`; refs `f:<fixed id>`, `b:<block id>`, `g:<group id>`). Version 1 is read and upgraded in memory (elements become blocks; a section with elements becomes a group; default arrangements are generated), and only version 2 is written; no model changes, so `rescue/0006_judge_screens` is still the one migration. The upgrade guesses which v1 section repeats per stretch (`sc_stretch`, or any section holding a list field): a v1 screen did not say. The four bundled templates are stored as v2.
- **Grid sizes.** Rows 12 / 18 / 28 for landscape / portrait / phone, 56 px rows, 8 px gaps; natural widths 1100 / 820 / 390. Limits per locked tile and per block kind live in `rescue/judge/tiles.py`; a group's height is its members' minimum heights plus one row for the stretch heading. A device arrangement may be missing, except landscape, which every page has.
- **The clock's link.** The screen's optional `clock: {"link": {"input": <Time input id>}}` says which Time input of the rules the run clock fills. Not linked (or absent) it is the first Time input with a limit, as before. The link decides the limit the clock counts to, the time a No show stores and the input the judge's seconds go to when a run is scored (`rescue/rules/service.py` `clock_node`); a link to something that is not a Time input is dropped.
- **Group `show`** stays (`always`, `last_round`) so Line's evacuation zone still shows on the last stretch only.
- **To dos.** A rule input counts as used when a block linked to it is placed in at least one arrangement of a page; a block placed on some devices but not all gets a Note.
- **The Conditions graph** is a view over `controls`: node positions are not stored (auto layout), and an incomplete chain lives in the browser session only and is not saved. It reuses the rule graph editor's look (`rg-node`, `rg-port`, `rg-link`) with a small canvas of its own, because the shared editor (`rule_graph_*.js`) is tied to the rule graph's data and server actions.
- **Fit** (designer preview) shows the whole device frame, width and height, never larger than real size; 100% is real size and scrolls.
- **Map taps** (D123): `chips` keep their links; the tile is drawn with a badge. One-tap is only for a lone yes/no row; a lone counter or list opens its entry.

**The designer's preview** takes the page width (the app's 1280 px cap is lifted on this page; the side column holds the inspector and three collapsible cards, Not placed and Checks open only while they have work). *Fit* scales the device frame to the width (at most 125%); *100%* shows it at real size and scrolls.

**Calls from the review rounds.**
- The button and the pop-up say **End of run**, not "End of game": the glossary bans `game` for Rescue.
- After a Yes the finished stretch's Lack of progress is read-only on the Scoring page ("Final: the checkpoint was reached"; Clear the answer or Review corrects it). The server still accepts a correction until the captain signs.
- *Clear the answer* also takes back the "run ended here" answer of that stretch, like Yes does.
- The designer's No row offers *Set to N*, *Add N* and *Advance*; the starter's default is *Set Lack of progress to 3*. A rule that does nothing (an empty No) is the same rule as none, so saving a screen alone never rewrites the rule set.
- A Scored run that staff entered and that never went through Advance counts as advanced for the flow inputs (Line Entry's Showed up) in draft, preview and Submit.
- Re-scoring skips runs still Running; Reopen is for Line and Maze runs only; the rule version of a Line graph includes the starter's scoring controls.
- A signature is never deleted: Not started, No show, a reopen and the judge removing the captain's signature **withdraw** it (`withdrawn_at`, `withdrawn_by`, `withdrawn_reason` on `RunSignature`; `objects` shows live rows, `every` all). The run page lists the withdrawn ones under "Withdrawn signatures".
- **Per-stage element types and tiles (main's Shape 40 and 41).** The migration is `rescue/0006_judge_screens`, after `0005_stage_element_types`. The designer's "Element types on the map", `link()` by id, the To dos and the Scoring page's chips read the stage's own types (`copies.rows(stage)`; no fallback to the site library). Its "make an element type" link goes to the Element types tab of the stage's first map, or to the Maps page while there is none. The judge pages score from the map document, which embeds its types and tile designs, so the stage's tile copies (and their `lost_links`) change a score only through a map saved after the edit; Tick everything and the maximum score read the same document. A tournament copy copies each source stage's judge screen (`screen.copy_stage`, linked by id against the twin's own rules and types), the way it copies tiles; a stage that never opened its screen starts from the library as any new stage. Who edits the screen is the Rules tile's capability (`league.configure`), so the organizer roles of #684 follow the Rules tile.
- `legacy_editor` and the Line and Maze judge adapters are deleted with their tests.

**Site templates and My schedule** (`rescue/judge/template_views.py`, `rescue/judge/schedule.py`, `core/views/referee.py`).
- The template library is a site page "Judge screen templates" (sidebar Settings, under Rescue rule sets): list with a League and name filter, Create, Load the bundled templates, Copy (shared `LibraryCopyView`), Delete, and an editor with the facts and the layout as JSON. The first visit loads the bundled file. A link in a saved layout is cleared (a template links nothing) and the save says how many.
- A name a bundled template has is refused for a new or renamed row (any case); a bundled row keeps its own name. Deleting a template unlinks the stages' screens one by one (logged), so they keep their layout and lose only "Update available".
- A Rescue judge is whoever holds the Rescue judge role in the tournament, seated on a run or not (an empty tab says so). The sidebar's My schedule shows for them.
- Rescue has no published schedule, so "published runs only" means what the calendar feed gives the public: a run with a time in a stage that is not a draft. Whoever may edit the schedule of the run's league sees all of that league's runs.
- The tab's To do / Done / All is a saved-filter-bar pick list (To do by default) carrying `?tab=`. Pills: Next up (the first run not started), Running, Scored, Signed, No show, plus Disputed beside them when the captain's signature disagrees; finished runs also say "Submitted · locked". Score opens the Start page, Continue the Scoring page and View the Review page. `rescue.judge.schedule.judge_url` is the one address builder (Simulation keeps its typed page); a finished run says "Submitted · locked" when the judge pages lock it.

**The judge pages' server side** (`rescue/judge/`: `access.py`, `pages.py`, `api.py`, `flow.py`, `signing.py`, `reopen.py`, `run_part.py`).
- `bundle.for_run(stage, run, page, caps, csrf)` is `build` plus `run` (`run_part.py`) and `page`. A photo is the newest of the team, or the newest of any slot of its robots, and is served by the judge routes `team-photo/` and `robot-photo/` (the inspection photo route needs the right to inspect, which a judge lacks). The inspection state is `none` (no inspection set up, or the league ignores it), `passed`, `missing` (not inspected) or `failed`; `url` is the team's inspection page only for someone who may inspect. `signatures` always has both keys (`null` when not signed) and `image_url` is a data URL. `map.png` is drawn at twice the editor's size (`detail=2`), per floor, with an ETag from the map's last save.
- **Locked** for the new pages is: signed, no show, or carrying the server's `submitted` mark (so a Scored run is locked after Submit but a Scored run from an older page is not). A reopen removes `submitted` and appends to `reopened`. Reopen is for `league.configure` (the Rescue committee and hosts), on a Signed or Scored run, with a required reason of at most 500 characters; the reason is the Activity entry's `reason` marker, both signatures are deleted and the run is Running. It has its own route on the run page (`stage_run_reopen`).
- A draft is saved without an Activity entry (one write per tap would bury the real steps); Advance, No show, signing, taking the captain's signature back, Submit and Reopen are Activity entries. `start.advanced` is the server's: a browser's value is dropped and Advance's stays. A draft keeps what the scorer wrote (`breakdown`, `earned`, `rescored`) and a Scored run from an older judge page takes a draft that replaces its old-format log (the score stays until Submit).
- Advance refuses a start check that is present and not `ok`, and the inspection gate; a check not yet answered is the page's to enforce. Submit needs the run Running (or Scored from an older page), the judge's signature and the captain's row, and refuses (409 `captain_signed`) a log whose entries, controls or clock differ from the stored draft once the captain signed. Signed means the captain answered (agreeing or not); Scored means the captain gave a reason. The captain may use the typed-name fallback like the judge.
- No show works on a Pending or Running run and nothing else; the stored time is the rules' run limit (0 when they set none), also on the staff paths (the edit form and the bulk bar). A no show's time is not a result: leaving a no show through the edit form starts from none.
- `unsign-captain` answers `{signatures, draft}`: the page adopts the stored log, which holds the server's event (`{seq, at (ms), label, server: true}`), so its next draft keeps it.
- Disputed is read from the captain's row: one extra query for a Runs page of any size, a pill (`rescue/_disputed_pill.html`) on the run page and in the Status cell.

## Public map designers (`/service/`): what was dropped

Round 7 replaces the earlier text of this section. **Dropped:** the Erebus Simulation world editor served by us under `/service/simulation/` (D33), the host-mode bridge, Simulation worlds on a stage, the AGPL duties of serving the bundle, slices P2a and P2b. **Kept:** the old CMS offered its editors at `/service` without login; D48 gives the committee that back with our own Line and Maze builders.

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

- A1. The clock limit is the Time input's `limit`; the organizer changes it in the rule builder (the bundled Line and Maze graphs say 300 s, the rules say 480 s; they stay as they are).
- A2. Every judge account sits on its runs through `RunPerson` as today.
- A3. Tournaments with inspections show the existing gate; a blocked robot blocks advancing, as `inspection_gate` does.
- A4. Robot and team photos come from the inspection record (`inspection.Photo`); a missing one shows "No photo" and is blocked until the inspection desk adds it. A tournament with no inspections shows only the team-name check.
- A5. A run is judged on one device.
- A6. No production data: layouts, map `elements` and computed `isLinear` are folded into the initial migrations / written on save; no data migration (AGENTS.md; no production yet, Portainer and local demos are wiped).
- A7. The 2026 Line rules apply as written; a regional tournament's local rules may differ, which is why 5.5.5, the evacuation round and the exit bonus come from the graph and the map.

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

**Round 2 review** (`critique-round2.md`: Judge screen tab, element types, builders' palette, public designers). Verdict: set up from a template in about 5 minutes; a rule set with a new input was a dead end; the biggest risk was screen settings that change scores. Taken:

| Finding | Change |
|---|---|
| MUST 1 Settings that change scores look like screen settings (Lack of progress limits, the input Advance sets, hideable start checks) | D32; "Changes scores" pill on element values |
| MUST 2 One fact, three answers (limit, to-do count) | One count function for both tools; the map field is "Slot length (s)" with a hint (it is the schedule fallback, not the clock) |
| MUST 3 Not placed: wrong consequence, a dead end for a new input | D30; the Scored by list offers every tick / ticks input; "Make an element type" |
| MUST 4 A template silently replaced element types | Template rules in section B |
| MUST 5 A dialog for every save; a version for every typo | D69 |
| MUST 6 A browser-only public builder loses maps | "Your maps in this browser", honest status ("In this browser only · not exported yet"), persistent storage requested, import asks first, "Sign in to save it to a tournament" keeps the map |
| SHOULD 7 Erebus embed: four year controls, two sets of file buttons, no source link in stage mode | One year control (the editor's), host mode hides the editor's New / Open / Save / .wbt, one Duplicate, the frame is inert when locked, source link everywhere (option B was chosen, D33) |
| SHOULD 9, 10 Editable regions invisible until hover; nested buttons in regions; no leave warning | Outlines on by default, two styles, regions as one Tab stop with names and values, `beforeunload` |
| SHOULD 11 Element form shows options that do not apply; five words for one link | Flags only where they apply; one verb ("Fills: Victims"); Custom marker removed; Reset and Delete explain |
| SHOULD 12, 13 Palette types go missing without a reason; overlay hard to read | "Not in this palette" line; floating tiles labelled and hatched darker, unreachable tiles crossed out, "Floating: no wall around it is joined to the outer wall" |
| SHOULD 14 The public builder does not look like the tournament builder | Same markers and pills, one placement word, "Standard set" |
| COULD 15, 16 Preview sizes and states; landing page wording | Fit / Actual size and a State pick list; a line for strangers, cards say what they build, sentence case |

**Not taken, and why:**
- *A docked inspector instead of pop-ups (SHOULD 8).* Not taken in round 2, **taken in round 5** on the organizer's decision (D34): the panel is docked at the side and selecting an element in the preview selects it there.
- *Remove Duration from the map data (MUST 2).* It is the schedule's fallback slot length (`RescueRun.length`); it is relabelled, not removed.
- *Show the graph's 05:00 in the preview and add a To do about 08:00 (MUST 2).* The organizer changes the limit himself in the rule builder and the bundled graphs stay as they are; the prototypes show 08:00 as a stand-in for whatever the Time input says.
- *Colour wall chains and orange wall islands on the Maze map (SHOULD 13).* Larger; the tile text says why a tile is floating. Kept as a later improvement.
- *`showSaveFilePicker` for Ctrl+S in the public builder (MUST 6).* Chromium only; export stays a download, with the status line telling the truth.

**Look (round 4).** All prototypes were rebuilt on the app's real CSS (origin/main, the new `--accent` of #596 / #619), its topbar, sidebar and footer (`skeleton.html`, `appshell.js`), cards, tabs, filter bar, tables, pick lists, dialogs and the `page-actions` bar; judge pages keep judge sizing on the same tokens (`look-brief.md`).

## Open questions

Rounds 3 to 7 are answered and written into the decisions above (round 7: D38 to D55). The open licence question is deferred by the organizer's decision: the Erebus World Editor is AGPL-3.0-or-later, nothing is copied from it, and the repository has no `LICENSE` file at its root. The CMS cognitive-target code and `mazeLinear.js` are MIT and credited.
