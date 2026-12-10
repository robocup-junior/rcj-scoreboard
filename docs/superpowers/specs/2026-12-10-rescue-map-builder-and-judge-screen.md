# Rescue judge screen, map builder, element types and public map designers (design)

Design only. Builds on the rule graph of #595 (`feat/rescue-rules-graph`: [graph design](2026-12-05-rescue-rule-graph-design.md), [format v4](2026-12-05-rescue-rule-graph-format.md), [math nodes](2026-12-08-rescue-rule-graph-math-nodes.md)). Plan: [../plans/2026-12-10-rescue-map-builder-and-judge-screen.md](../plans/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes (outside the repo): `project-map/judge-screen-prototype/index.html`, screenshots in its `shots/` folder, the two UX reviews in `critique-judge-flow.md` and `critique-builder-designer.md`, research notes in `erebus-notes.md`, the organizer's answers in `round2-brief.md`.

**Status.** Round 1 was written while the organizer was away (decisions marked as calls). Round 2 folded in the organizer's answers to the ten open questions and four new directions: computed linear/floating maze tiles, configurable element types, a designer built as fixed pages with a live preview and an in-place editor, and public map designers including the Simulation (Erebus) world editor. Round 3 folds in the organizer's answers to the eight questions of round 2 (End of game is the only early end; hand-corrected scores are overwritten; no override of a blocked start check; the run limit is changed in the rule builder, not here; worlds on a stage; our Line and Maze builders served under `/service/`; nothing stored for anonymous users) and the UX review of the round-2 screens ("Critiques and what changed"). Decisions are D1, D2, …; round 5 settled the rest ("Open questions"). The rules quoted are the Rescue Line 2026 rules (`line2026.pdf`, last updated 2026-03-29).

**Round 6 (after the first two slices).** The organizer wants **no change to the rules or the bundled graphs**: slice S0 (two inputs added to Line 2026) is dropped and its PR closed. *Checkpoint reached* becomes a judge-screen control that scores nothing; *Showed up* follows from the flow (the judge advancing); and controls can carry **"When … is … → action" rules** kept in the layout (D36, D37).

**Round 5.** The organizer decided the last three open questions: (1) **the Erebus world editor is served by us, unmodified, under `/service/simulation/`** with a source link (option B, D33); the host-mode bridge goes to the upstream project as a pull request; the AGPL duties and the open licence question are written under "Licence of the served Erebus bundle"; (2) **the in-place editor is a docked inspector panel at the side, not a pop-up** (D34); (3) **the Judge screen tab shows the rule graph's Time limit read only** (D35). Slices that do not serve the Erebus bundle do not wait for the licence question.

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
| **Layout** | The document with the element types, the pages' settings and where each input appears. Element types belong to the rule-set version (D25, D31); the cosmetic rest is stored on the rule set and bumps nothing. |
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
| D25 | **New (organizer B, round 3: 8).** Element types are configurable in the Judge screen tab (Elements): scored types take their role from a graph input and assign its values; not-scored types carry flags. **They belong to the rule-set version; a template carries them** | Victim kinds with their values; black tiles |
| D26 | **New (organizer C; round 5: docked).** The designer is the three fixed pages, each a live preview with an in-place editor: click an element in the preview and the **docked inspector panel** at the side shows what can be set (D34) | Edit what you see |
| D27 | **New (organizer 9).** Layout templates: the app ships templates from the committee, everybody can make their own | Starting point without lock-in |
| D28 | **New (organizer 5, 3).** "Not correct" on the start screen **blocks** the run until it is fixed (inspection, team name, robot photo, team photo). **Nobody can continue past a blocked check, not even the head judge**: it must be fixed (photo, team, inspection) before the run can start | The wrong robot must not be scored |
| D30 | **New (review).** One rule for an input on no page: yes/no and numbers show under "Other inputs"; an input that needs an element and has no element type is 0 for every run; both are To dos with the same words everywhere | A to-do must lead to its fix; "score 0" for a penalty quietly favours teams |
| D31 | **New (review).** The element types (which input a type fills, the values it assigns, the flags that change linear / floating) are part of the rule-set version (D25), as are the graph and its constants. The cosmetic rest of the layout (labels, order, which page an input is on) is saved with the rule set and carries no version of its own. A layout-only save bumps nothing and shows its own timestamp; a change the evaluator reads makes a rule version and re-scores (D24), after a dialog that counts the effect | "Rules changed" pills must mean something; routine saves need no dialog |
| D32 | **New (review).** Limits and the Team name check are rules, shown read only in the designer | A screen setting must not change points |
| D29 | **New (organizer D, 6, 7).** `/service/` serves **our own Line and Maze map builders** publicly, in the browser only (no login, nothing stored on our server), next to the Erebus Simulation world editor. Inside a tournament the same builders save into the stage, which needs a login | The old CMS offered its editors at `/service`; the committee wants them back, and ours are the ones tournaments use |
| D33 | **New (round 5, organizer).** The Erebus Simulation world editor is **served by us, unmodified, under `/service/simulation/`** (option B), with a visible "Source and licence" link and the pinned upstream commit. The host-mode bridge (`?host=1`, postMessage) is an upstream pull request; no editor code is copied into this repository | The committee's editor is what organizers expect; the stage page can embed it; keeping it an unmodified separate program keeps the AGPL duties small (see the Licence section) |
| D34 | **New (round 5, organizer).** The in-place editor is a **docked inspector panel** beside the preview (never a pop-up): clicking an element in the preview selects it in the panel, and so does a Check or a Not placed entry; Esc clears the selection. The Not placed and Checks cards stay visible | A pop-up covers what you edit and moves around; a docked panel is stable and keyboard friendly |
| D35 | **New (round 5, organizer).** The Judge screen tab shows the **rule graph's Time input limit, read only** (e.g. "Run limit 08:00 · from the rules · change it in the rule builder"), on the Start page's clock card and the Scoring page's clock block, so the organizer sees what the judge's clock will do. It is never edited here (D9, D32) | One place decides the limit; the designer shows what the rules say |
| D36 | **New (round 6, organizer).** **Controls and conditions.** A *control* is something the judge taps that is not a graph input: *Checkpoint reached* (✓ Yes / ✕ No) is the first. It is created and placed in the designer, stored in the layout, and **scores nothing by itself**. A control can carry a small list of rules, **"When <control> is <value> → <action>"**, with three actions: **advance** (go on to the next round), **add N to an input** (for example one Lack of progress), **set an input to a value** (for example 3). They are applied in the browser and **recalculated by the server from the judge log** (the log holds the control values, never the effects). Rules that touch a score are rule-version data (D31) | The organizer wants "not reached → one more lack of progress" without touching the graph |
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
- **Save** (D31): a layout-only save (labels, order, pages) saves directly with "Saved. No score changes.", shows "Judge screen saved 14:32" and does not bump the rules version. A change the evaluator reads (element values, score-affecting flags) opens a dialog titled "Save and re-score 31 runs?" in warn styling: what changed; the effect ("16 scores change: 9 signed, 2 corrected by hand (the correction is overwritten). Rankings of Round 1 and Round 2 change for 3 teams."); "Old scores stay in each run's history."; buttons "Show the 16 runs", "Cancel", "Re-score 31 runs".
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

**Where it is stored and how it is versioned.** In the layout under `controls` (not in the graph). The rules that touch a score (*add*, *set*) are part of the score-affecting layout (D31): saving them bumps the rule version, shows a "Changes scores" pill on the control, and opens the "Save and re-score N runs?" dialog. A control's label, place and an *advance*-only rule are cosmetic.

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

## Public map designers (`/service/`) and the Simulation world designer

**What the old CMS had.** `/service` (routes/service.js, `views/service_home.pug`) served the map editors without login: Line (`/service/editor/line/:rule`), Maze (`/service/editor/maze/:rule`), Simulation 2025 (`/service/editor/simulation/2025`), Simulation 2026 (redirects to the new Erebus editor; the classic one stays at `/service/editor/simulation/2026/classic`). Editors keep the map in the browser and import / export JSON (and PNG, scoresheet PDFs); nothing is stored on the server.

**Erebus World Editor** (robocup-junior/erebus-world-editor, https://world.erebus.rcj.cloud/): a **static** Vue 3 + TypeScript + Vite site, no server, AGPL-3.0-or-later, made by the Rescue Simulation committee. It keeps maps in the classic editor's JSON (`cells` keyed `"x,y,z"` with tiles at odd coordinates, `roomTiles`, `startTile`, `area4Room`, `"rules": 2026`), has rules by year (2026, a 2027 draft), room checks (reachability, victim placement), 12 languages, and **exports Erebus world files** (`.wbt`) for Erebus 26 and 27. Details, sizes and format samples are in `erebus-notes.md`. The map JSON shares its lattice with the Maze map editor's `cells`, so a single map model underlies Maze and Simulation.

**What is decided and what is not.**

- **Decided (D29):** `/service/` serves **our own Line and Maze map builders** publicly, browser only; nothing stored on our server for anonymous use.
- **Decided (round 5, D33):** the Simulation world editor is **served by us** under `/service/simulation/`, unmodified, with a source link. The host-mode bridge is proposed upstream. Until that pull request is merged, the stage's Worlds page works with **Upload world** (P2a) and the editor opens in its own page; the embedded `Save to this stage` follows the merge. The prototypes show both (`service-home.html` and `sim-designer.html`, `?erebus=link|embed`).

| Option | What | Licence consequence | Cost |
|---|---|---|---|
| **A. Link out** | `/service/` links to https://world.erebus.rcj.cloud/ (the committee's own site). A stage's **Worlds** page stores the world JSON (and optionally the `.wbt`) the organizer exports there and uploads here | none for us: we ship no Erebus code | smallest; no live editor inside a stage |
| **B. Serve the editor ourselves** | Serve the **unmodified built editor** under `/service/simulation/` and embed it in a stage's Worlds page through a small host-mode bridge (postMessage: the editor announces itself, the host sends the map to load, the editor reports changes and offers the `.wbt` export) | **AGPL-3.0-or-later**: the served build must offer its source and keep its notice (a visible "Source and licence" link, the pinned commit); the host-mode change is a modification, so it goes upstream as a pull request; no editor code is copied into this repository; this repository has no `LICENSE` file at its root, which must be settled before any code is combined | a small upstream change, a static-files route, a build step in the image, a stage Worlds page with the bridge |
| C. Port the editor into this repo | a large TypeScript app (6,000+ lines of model code, OpenCV room-4 reading), tracked against upstream | would make this repository's code subject to AGPL | rejected |

Both options need the same stage side: a Simulation stage **owns worlds** (an uploaded or saved JSON per world, a run may name one, optional; the judge screen stays panel only and shows its name). **Chosen: B** (D33); A (a link to the committee's site) stays as the fallback on the landing page if the bundle is not built (for example a local checkout without Node). Order: P2a first (it unblocks worlds on stages), then P2b.

- **Public access (D29)**: `/service/` lists "Map designers": **our own Line and Maze map builders come first** (the same builders tournaments use, in public mode), then the Erebus Simulation editor. No login; each is stateless: the map lives in the browser, import / export JSON (CMS compatible), PNG, scoresheet PDF. Nothing is stored on our server for anonymous use, so there is nothing to moderate. Saving into a stage needs a tournament login, on the stage's Maps page.
- **In a tournament**: a Simulation stage gets a **Worlds** page (like Maps) with the world's name, rules year, `Download JSON`, "Used by N runs" and the locked state (judged runs); an **Upload world** button (JSON exported from the editor), and, once the host-mode bridge is upstream (D33), the embedded editor with `Save to this stage`, `Duplicate` and `Download .wbt`. Worlds are stored as `RescueMap`-like rows (the Simulation stage type is allowed to own maps; its judge screen stays panel only and shows the world's name; the run's map is optional). Line and Maze in public mode have the Geometry mode and the Elements palette of the committee's standard element types (read only: there is no rule set, so no custom types and no inputs), so a public map can be exported with its elements; export JSON (CMS compatible), PNG, scoresheet PDF.
- **Licence of the served Erebus bundle** (D33). Upstream is **AGPL-3.0-or-later**. What that asks of us for an **unmodified** build, and what we do (this is an engineering reading of the licence, not legal advice; the maintainers confirm it):
  - **Offer the source.** The built bundle is object code: convey it with, or offer over the network, its Corresponding Source (AGPL §6, §13 for network users). We offer it as a visible "Source and licence" link on every page that serves or embeds the editor, pointing at the exact upstream commit the bundle was built from (the commit is pinned in `scripts/build_erebus.sh` and printed on the page), plus the build recipe. No source copy is hosted by us; the link is to upstream at that commit.
  - **Keep the notices.** The licence text and copyright notices of the bundle stay in it and are served next to it (`/service/simulation/LICENSE`); the build does not strip them.
  - **Keep it a separate program.** Served as static files under its own path; embedded by `iframe` and `postMessage` only, never linked, imported or compiled into our code, so our code is a separate work (an aggregate in the licence's sense) and not a derivative. Nothing from the editor is copied into this repository; the bundle is built in the Docker image and CI from the pinned commit and is not committed.
  - **No modification.** What we serve is upstream's own build. The host-mode bridge is a modification, so it is an upstream pull request; we serve a build that contains it only after it is merged and released. If we ever must patch it before that, the patch is published (§13) at the same link and this section is revised first.
  - **Open licence question for the maintainers (not blocking the other slices).** **This repository has no `LICENSE` file at its root.** An aggregate of an AGPL program with code of another licence is fine, but the maintainers should decide and add the repository's own licence (or state that it is unlicensed / all rights reserved) before P2b is merged, and confirm that serving the unmodified bundle with a source link is what they want. Until then only P2b waits; every other slice, including P2a (worlds by upload) and the public Line and Maze builders, does not need the answer.
  The CMS maze algorithm is MIT (notice kept).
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
| MUST 5 A dialog for every save; a version for every typo | D31 |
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

Answered by the organizer in rounds 3 and 4 and written into the decisions above: End of game is the only early end (D9); hand-corrected scores are overwritten on a rule change (D24); no override of a blocked start check (D28); the limit is changed in the rule builder (D9); a Simulation stage owns worlds, a run may name one, the judge screen shows its name; `/service/` serves our Line and Maze builders (D29); nothing is stored for anonymous use (D29); element types belong to the rule-set version and templates carry them (D25).

No open questions are left. The last three were answered in round 5: the Erebus editor is served by us (D33; only the repository's licence is for the maintainers to settle before P2b merges); the in-place editor is a docked inspector (D34); the Judge screen tab shows the Time limit read only (D35).
