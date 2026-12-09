# Rescue map builder, judge-screen designer and the judge's flow (design)

Design only. Builds on the rule graph of #595 (`feat/rescue-rules-graph`: [graph design](2026-12-05-rescue-rule-graph-design.md), [format v4](2026-12-05-rescue-rule-graph-format.md), [math nodes](2026-12-08-rescue-rule-graph-math-nodes.md)). Plan: [../plans/2026-12-10-rescue-map-builder-and-judge-screen.md](../plans/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes (outside the repo): `project-map/judge-screen-prototype/index.html`, screenshots in its `shots/` folder, the two UX reviews in `critique-judge-flow.md` and `critique-builder-designer.md`.

The organizer was away while this was written. Every decision below is a **call** (D1, D2, …) that can be reversed; the questions only the organizer can answer are under "Open questions", each with a recommended answer. The rules quoted are the Rescue Line 2026 rules (`line2026.pdf`, last updated 2026-03-29).

## Intent

The rule graph says *what* is scored. It deliberately says nothing about *where* a judge enters it. #595 left that to "a later map builder / judge-screen designer": today's three judge screens (`judge_line.html`, `judge_maze.html`, `judge_simulation.html`) are hand-written per league and bound to the graph by adapter names (`binds`: `line.items.gap`, `maze.victims`, …) that live in code. A new input, or a duplicated one, scores its default for ever, because nothing can fill it.

This design makes the judge screen **data**, in three pieces:

- **A. Map builder.** On a map the organizer places scoring elements and links each to a graph input; per input they decide whether the judge enters it **on the map** or **next to the map**.
- **B. Judge-screen designer.** The organizer orders what is entered next to the map: steps, groups and sequences ("per checkpoint stretch: lack of progress and checkpoint reached, then the next stretch").
- **C. The judge's flow** these two produce: run list → start screen → scoring screen → summary with signatures.

## Goals

- A judge on a tablet scores a whole run (Line, Maze, Simulation) from the screen the organizer designed, with every graph input fillable.
- The organizer sees what is not yet linked or placed, as a to-do list, in both tools, with the same count in both.
- The score the judge and the captain see before signing is the score the rules give (the graph's own evaluation, with its breakdown), also without wifi.
- A misclick is always one tap from undone.
- The bundled Line 2026, Maze 2026 and Simulation 2026 come with a ready layout, so a new stage works the day it is made.

## Non-goals

- Free-form screen design (colours, arbitrary positions, own widgets). The designer orders and groups; the app draws.
- Changing the rule graph editor, except the two input additions in "Proposed changes to the bundled graphs".
- Soccer, Technical Challenge (keeps its own form) and public pages.
- A native app. The judge screen stays a web page that can be installed to the home screen.

## Anti-goals (a failure even if it technically works)

- A judge who cannot tell whether the tablet saved their work.
- A judge who loses a run's input because wifi dropped.
- A score the captain signs that the server later changes without anyone deciding.
- A screen setting that changes a score (the review found one: see D18). Layout settings never change points; only what the judge enters does.
- Rule or map edits that silently re-score or re-shape runs already judged, or judge teams of one round under different rules without a decision.
- A designer so open that an organizer can build a screen that cannot score.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **1. Keep per-league screens, only add inputs by hand** | Cheapest, but every new rule set needs code; duplicated inputs stay dead | Rejected: it is the problem |
| **2. One generic "form from the graph" (list every input in graph order)** | Zero design work, any rule set works; but a judge with a robot running cannot use a form of 30 inputs, and nothing is on the map | Kept as the **fallback**: an input nobody placed shows under "Other inputs" at the end of the side panel, flagged |
| **3. Map builder + designer + a fixed flow frame (chosen)** | Two small tools, one flow every judge learns once; the organizer decides placement and order; some build effort | **Chosen** |
| 4. Fully free layout editor | Most flexible; judges get a different screen per tournament, untestable | Rejected |

The split into two tools was reviewed (see "Critiques"): the review preferred one tool for every per-input decision. Open question 1 asks; the design below keeps the organizer's model and removes the failure modes.

## Vocabulary

| Term | Meaning |
|---|---|
| **Input** | An input node of the rule graph (`tick`, `ticks`, `count`, `capped`, `time`, `list`). It is what the judge records. |
| **Element** | A physical thing on a map that a judge can tick: a Line gap, a speed bump, a ramp, a Maze checkpoint, a victim, a blue tile. Element *kinds* are a fixed catalogue per league (below); an element is a placement of a kind. |
| **Link** | Connects an input to a source of values: an element kind, a row source, the run clock, or "set when the run starts". Replaces `binds`. |
| **Mode** | Per input: **On the map** or **Next to the map**. |
| **Row source** | Where a `list` input's rows come from: one per checkpoint stretch, one per placed element, or added by the judge. |
| **Step**, **round** | A step is one part of the side panel flow: a *group* (inputs together) or a *sequence* (the same fields once per row of a list; each row is a **round**). |
| **Layout** | The document of links, modes, row sources and steps. Stored with the rule set version. |

On screen the organizer sees none of "link", "mode", "row source" (D19): one question per input, **"How does the judge enter it?"**, with plain answers.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Links, modes and steps are one **layout** document stored on the rule set version next to the graph, never inside the graph | Keeps #595's decision (the graph holds rules only); a run that pins a rule version pins its screen too |
| D2 | `binds` is replaced by links. The bundled graphs keep `binds` only as the starter layout generator, then it is removed | One mechanism; a duplicated input has no link and shows in the to-do |
| D3 | **Elements are map data, links are rule-set data.** A ramp is placed on a map; "ramp is the input Ramp, on the map" is decided once per rule set | Maps stay CMS-compatible (tile flags as today); all maps of a stage behave the same for the judge |
| D4 | Mode by input type: `ticks` On the map (default) or Next to the map (a checklist); `tick` Next to the map (default) or On the map (a marker tile); `count`, `capped`, `time` Next to the map only | A number on the map has no obvious tile; ticks are naturally spatial |
| D5 | A `list` input has one **row source** and a **source per field** (By the map / By the judge); judge fields are On the map or Next to the map | Line stretches (tiles from the map, lack of progress and reached from the judge) and Maze victims (type and state from the map, identified and kits from the judge) need exactly this |
| D6 | The **flow frame is fixed**: run list → start → scoring → summary. The designer arranges only the scoring screen's steps (and what advancing from the start screen sets) | Every judge learns one flow; no designer can remove signing |
| D7 | The scoring screen is **map + side panel** (Simulation: panel only). Landscape tablet: map left, panel right 380 px. Portrait tablet: map on top and fixed, the panel scrolls under it. Phone: the panel first (the path list is the input), the map below as an overview; Maze keeps tabs | Judges use tablets; a 22 px dot is not a target; on a phone the list, not the map, is the input |
| D8 | Selecting a tile fills the panel's "On tile N" list; it never changes the current stretch. The stretch changes by the round dots or next/previous | A stray tap on the map must not move the judge's place |
| D9 | **One run clock** for the run's slot. The **judge starts it** (as organizers asked); the start screen shows the scheduled time and how late it is, and the judge can **correct the start time** with a logged reason (the rules: the game begins at the scheduled time whether or not the team is present, 5.3.4). There is **no Pause and no Reset**. **End of game** (5.7) stops the clock and records the game time. The clock limit is the Time input's limit, else the map's duration. The clock fills the `time` input | A late team has less time left, as the rules say; a reset button could wipe a running run |
| D10 | **Undo is an event log**: every change is an event with a sequence number; the Undo button names the last one; History lists the saved events; every toggle also toggles back | Undo is also the audit trail and the sync unit |
| D11 | **Local first.** Every change is written to the tablet at once and sent to the server in the background; the header always says where it is saved (six states, see Offline) | Flaky wifi must not cost a run |
| D12 | The pre-calculation runs **in the browser** with a JavaScript port of the graph evaluator, proved equal to the Python one by shared fixtures; the server recomputes on submit and is authoritative | The captain must see the number offline; one source of truth stays the server |
| D13 | **Summary has two parts**: the judge checks and signs, then hands the tablet to the captain in a **full-screen captain view**: the score, a plain list, a large pad, **"I agree" / "I do not agree" with no default**. Both signatures → `Signed`. Judge only → `Scored`. **Any change after the captain signed clears the captain's signature.** A captain who disagrees writes why | The rules give the captain one minute (8.1.3); the captain's step must be readable and deliberate |
| D14 | A run **pins** the rule set version (graph + layout) when the judge presses Start on the start screen | Judged runs never change under the judge |
| D15 | Maps with judged runs stay locked as today; link changes make a new rule version, with a per-round effective date (D24) | Same rule as now |
| D16 | Maze: whether a victim sits on a floating tile is set by the organizer on the tile in the builder (a field By the map), not asked per victim of the judge | The tile floats or not; fewer taps, fewer wrong answers. The old judge field stays possible (By the judge) |
| D17 | Judge-mode styling: 16 px text, 48 px targets with 56 px for the main controls (steppers, Yes/No, element toggles), a darker orange for filled orange (`#c24814`, 5.0:1 with white) until #596 changes `--accent` for the whole app | #596; tablets in bright halls |
| D18 | **Checkpoint not reached does not end the run.** Pressing No asks "Robot moved on to the next checkpoint (after 3 failed tries)" or "The run ended here"; only the second marks later stretches not reached (one event, one Undo). The designer has **no** "stop at first not reached" setting | Rule 5.5.5: after three failed attempts the robot may proceed to the next checkpoint and keep scoring; the review found the first draft would have under-scored such runs |
| D19 | **The evacuation zone sits in its own round of the sequence**: the round of the stretch that holds it (today `EvacuationAreaLoPIndex`, in practice the last stretch) also shows *Victims in the order rescued* and *Exit bonus reached*. Lack of progress there also lowers the multiplier, and the round says so | Rule 5.6.8; the zone is part of the path, not a separate tab after it |
| D20 | **End of game is the primary button while the game runs**; *Check and sign* becomes primary after it. The robot reaching the goal and stopping for 5 s ends the game too (5.7.2c) | A loud "Check and sign" during a run invites an early finish |
| D21 | If the server's score differs from the one the captain signed, **the server never replaces it silently**: the run is flagged for the head judge and both numbers are kept until they decide. With the parity test it should never happen | A signed number is a promise |
| D22 | One **inputs list** component is shown in both tools (same rows, same words, same counts); its to-do counts both *needs a way to be entered* and *needs a place in the flow*. Its heading names the scope ("For every map of RL Main · rule set Rescue Line 2026"); the map card says "Map A only". Two saves with plain names: *Save map* (placements) and *Save judge screen layout* (makes rules version N+1) | The review's biggest finding: two tools, two "done" states that disagreed |
| D23 | Plain wording on screen (D-vocabulary): one question per input; no `tick`/`ticks`, link, mode, row source | Organizers think in what the judge does |
| D24 | A rule-set change names **who it applies to**: runs judged keep their version; runs of the current round that have not started keep the old version by default, new version from the next round (an explicit "use it now" exists) | One round is judged one way |

## Proposed changes to the bundled graphs

Both are small and were checked: with them the Line 2026 graph passes the graph check (only the note that a new input has no link) and the Python and the JavaScript evaluators give the same score on a sample run.

1. **Checkpoint reached** (the input the judge screen needs and the graph does not have). Add a `tick` field `reached` ("Checkpoint reached") to the list input *Stretches between checkpoints* (`in_stretches`), and insert one **If** node: `t_stretch.points → If(then)`, `If(else) ← Number 0`, `If(condition) ← in_stretches.reached`, `If → t_stretch.out` (the Sum). The If lifts over the column like every other node. Effect: a stretch pays its tiles × points per try only when its checkpoint was reached; today every stretch pays whether the robot reached its checkpoint or not, which differs from the old Line scorer. The last stretch (`list1`, *Stretch from last checkpoint*) has no checkpoint and needs no field. 3 new nodes, 4 links changed or added.
2. **Showed up**. Add a `tick` input "Showed up" and replace the constant `fx_5` (5) feeding `sum_raw` with `If(showed up, 5, 0)`. The math-nodes spec already announced this. The input is linked as **Set when the run starts**: advancing past the start screen sets it to yes; a no show never reaches scoring.

Re-scoring runs judged before the change: the layout carries a `legacy` value per added input ("for runs judged before this input existed: yes"), so a re-score does not zero their stretches.

## A. Map builder

The existing map editors get a second mode next to the tile tools: **Tiles | Scoring**. Tiles mode is unchanged (geometry, Start, Exit, walls). Scoring mode is where elements are placed and the inputs are linked. Screens: `map-builder-line.html`, `map-builder-maze.html`.

- **Inputs list** (left; the shared component, D22), heading "13 inputs · 4 to do". **To do** first: an input with no way to be entered (a duplicated input, a new one, `Stretch from last checkpoint`, `Time`, `Showed up`). Each to-do row offers the likeliest answer as one tap that **states its effect** ("The run clock fills it; nothing to place"); after it the row stays in place, highlighted, with "Linked Time to the run clock · Undo". The rest is one line per input: `Ramp · taps it on the map · 2 placed`, expanding to change how the judge enters it. Clicking a placeable row arms its element as the placing tool.
- **Placing.** Click a tile (or move with arrow keys and press Enter) to add or remove the armed element; the tile inspector has "Add element ▾". Speed bump, Ramp, Obstacle and Checkpoint are placeable; **Custom marker** (a generic tick marker; its label is the input's name) lets any new `ticks` input be placed. Gap, Intersection and Seesaw come from the tile graphics: they are not in the palette; one line says "Gaps (2), intersections (2) and the seesaw (1) come from the tiles you drew in Tiles mode". Maze adds Blue tile, the four victim kinds and the Floating tile attribute. Placed elements are labelled tags without a check box.
- **Checks** (right, with what only the map knows: the stretches, the victim rows): *Must fix* (danger: a layout that cannot score), *To do* (warn: "Time is not set up yet: the judge finds it under Other inputs"), *Note* (mute: "No ramp on Map A"); passes fold into "7 checks passed ▸"; every check is a button that focuses the input or tile.
- **Locked map**: the alert offers **Duplicate map**; *Save map* is disabled; *Save judge screen layout* stays ("makes rules version 4; judged runs keep version 3").
- **States** shown: no maps yet, an input removed from the rules, a save conflict ("Someone saved after you opened it. Reload.").
- **Tablet and phone**: the builder is a desktop tool; at tablet width it stacks; at phone width it shows the to-do and checks ("open this on a larger screen to place elements").

**Element catalogue** (fixed per league, defined in code beside the map normalizers; the first rows are today's tile data, so existing maps need no change):

| League | Element kinds | Where it sits | Placeable |
|---|---|---|---|
| Line | gap, intersection, seesaw | the tile type (`tileType.gaps/intersections/seesaw`) | from the tile |
| Line | speed bump, obstacle | `tile.items.speedbumps/obstacles` | yes, count per tile |
| Line | ramp | `tile.items.rampPoints` | yes |
| Line | checkpoint | `tile.checkPoint`; cuts the path into stretches | yes |
| Line | custom marker | new `definition.markers[]` | yes |
| Maze | checkpoint, speed bump, ramp, stair | tile flags | yes |
| Maze | blue tile | `tile.blue` | yes |
| Maze | victim (letter PHI/PSI/OMEGA, cognitive) | `tile.victims[edge]`, `tile.cognitiveTargets` | yes |
| Maze | floating tile (attribute) | new `tile.floating` | yes |
| Maze | custom marker | `definition.markers[]` | yes |

Weighted items (a Line tile with n intersections, ramps, obstacles or seesaws gives n rows on the judge's one mark) behave as today (`WEIGHTED_ITEMS`).

## B. Judge-screen designer

The rule set's **Judge screen** tab (next to **Graph**), `screen-designer.html`. The **starter layout** is generated from the graph (from `binds` for the bundled sets, from input types for a new set, D2) and always valid; the committee ships the bundled layouts with the library and an organizer adjusts them.

- **Left**: the shared inputs list (D22), statuses `On the map`, `In the flow · step 1`, `Run clock`, `Set at start`, **`Not placed`** (the to-do: `Add to step…`).
- **Flow** (centre): the fixed **Start screen** card (what the judge confirms, the clock, No show; "advancing sets Showed up = yes"), the editable **steps**, the fixed **Summary** card; elements on the map appear as a read-only card beside the steps.
- **A step** has a title and its inputs. *Group*: inputs shown together. *Sequence*: one round per row of a list, wording generated from the list ("One round per checkpoint stretch"). Sequence options (shown only once a list is in the step): highlight the round's tiles on the map; show the round's elements in the panel; ask what happened when the answer is No (display only, D18); a last round from a second list (the stretch after the last checkpoint); **also show in the round with the evacuation zone** the victims and the exit (D19).
- **Operations**: add, rename, reorder (drag handle plus Move up / Move down, focus stays on the moved step, announced), remove (inputs return to Not placed), **Move to step ▾** on every input chip, Undo / Redo (Ctrl+Z / Ctrl+Y), *Reset to the starter flow* in a "⋯" menu with a confirmation.
- **Preview**: the **side panel of the selected step at 1:1**, interactive, without the map; one button "Preview as the judge…" opens the full scoring screen.
- **Checks** as in the builder (three pill kinds, folded passes, each a button).
- **Versions**: the header says "Editing version 3 · saving makes version 4"; Save asks which runs get it when runs exist (D24).
- **Unplaced inputs never block judging**: they are appended to the side panel under "Other inputs", and flagged in the to-do, so judging never fails (the graph's own rule).

**Default flows** (starter layouts of the bundled sets):

| League | Steps |
|---|---|
| Line | One step, *Along the path*: a sequence over *Stretches between checkpoints* (Lack of progress, Checkpoint reached) plus the last round from *Stretch from last checkpoint* (Lack of progress), which also shows *Victims in the order rescued* and *Exit bonus reached* (D19). On the map: Gap, Speed bump, Intersection, Ramp, Obstacle, Seesaw. Start: Showed up. Clock: Time. |
| Maze | One step *Run totals*: Lack of progress, Misidentified victims, Exit bonus reached. The panel's top card is the **selected tile** (its Blue tile visits, the selected victim's Rescue kits). On the map: Checkpoint, Speed bump, Ramp, Stair, Blue tiles (a ×n chip), Victims (Identified). Clock: Time. |
| Simulation | One step *Result*: Score, Time, both typed from the simulator (the clock is a reference). No map. |

## C. The judge's flow

### 1. Run list (`run-list.html`)

The judge account sees **its** runs (the seats on `RunPerson`), by time. A running run is pinned first (**Continue**), the next pending run is highlighted (**Next up**, primary **Start**). Columns: time, field, team (and number), map, round, status pill, offline state, action. Filter `To do | Done | All`. A `Scored` run shows "signatures missing" and **Get signatures**. Below 700 px the rows are cards. Offline: the list downloads the bundles of the next runs; each pending row says **Ready offline** or **Not on this tablet yet** (Download); a banner above the list says when the tablet is offline, has an unsent finished run, or a run is open on another tablet.

### 2. Start screen (`start.html`)

Per run: team name, round, field, map, scheduled time.

- **Four checks**: *Inspection approved* (only when the tournament has inspections; read only from the existing gate; a blocked robot shows its reason in red and disables advancing), *Team name*, *Robot photo*, *Team photo*, each with **That's correct** (→ *Confirmed ✓*, Undo) and **Not correct…** (reason, note). "Another team is here" opens that team's run; the other reasons flag the run for the head judge and **do not block**. **Confirm all** is the shortcut for the usual case.
- **Run clock** (counts up, shows time left): status flag *Not started / Running / Time is up*, the scheduled time and how late it is, **Start clock**, **Correct the start time…** (minutes earlier, required reason). No Pause, no Reset (D9). Warn colour in the last minute; at the limit it stops.
- **No show** (confirm dialog; score 0, locked, next run offered). If the team is absent the judge starts the clock; at the limit it stops, a banner says so and **No show** becomes the solid primary action.
- **Advance** ("Team is here · start scoring →"): enabled when every shown check is decided and nothing blocks; it sets *Showed up* (the 5 points), pins the rule version, sets the run to `running`, and opens the scoring screen with the clock still running.
- Portrait and phone: the clock card comes first.

### 3. Scoring screen

- **Header**: breadcrumb, a clock block (flag, elapsed time, time left, **Start clock** when not started), the sync pill.
- **Map** (Line `line-score.html`, Maze `maze-score.html`): elements are chips with a check box and a full word (*Speed bump*, *Intersection*), 52 px tall; tapping toggles. Tiles outside the current stretch stay tappable, with a toast that names the stretch ("Obstacle on tile 15 ticked · stretch 3 · Undo"). The current stretch has a 4 px frame; the other tiles dim only their art, never their chips.
- **Panel, Line** (no step tabs; the stretch rounds are the flow): *Stretch 2 of 4* heading with a status pill, round dots with ✓ / ✕ (not colour alone), the stretch label and tiles; **Lack of progress** (− n + on its own full-width row, 56 px) with "Try 2 · 3 points per tile"; **Checkpoint n reached** (✓ Yes / ✕ No); the stretch's **elements** in path order as 56 px toggles (the same toggles as on the map); previous / next. **No** asks "Robot moved on to the next checkpoint" or "The run ended here" (D18); "ended" marks later stretches not reached with one Undo, and entries after that are tagged "after the run ended". The last round adds *Victims in the order rescued* (+ Live / + Dead with "counts / does not count yet") and *Exit bonus reached*, and says that lack of progress there lowers the multiplier by 0.05 each (D19).
- **Panel, Maze**: the **selected tile** card on top (blue-tile visits −/+ with "visit 2 pays 20", the selected victim's identified toggle and kits with their cap), run totals below, progress. Tapping a blue chip adds a visit with a toast and Undo.
- **Simulation** (`sim-score.html`): panel only; clock as a reference, Score (keypad), Time typed from the simulator (minutes and seconds), a clamp note.
- **Footer**: **Undo** (names what it takes back; disabled when there is nothing), **History** (the saved event log), **Score so far**, **End of game** (primary until pressed; a dialog says which time is recorded), then **Check and sign →** (D20).
- **Time up**: at the limit the clock stops and a flag says so; scoring stays possible.

### 4. Summary (`summary.html`)

Left, what was scored, in the designer's order, each group with **Edit** (back to that round). Right, **Score** (big number), "Calculated on this tablet from the rules *Rescue Line 2026*. The server checks it when you submit. If it differs, the head judge decides and both numbers are kept." (D21), the **breakdown** from the graph (showed up, element points, stretch points, last stretch, exit bonus with its lack-of-progress deduction as a sub-line, score before the multiplier, evacuation multiplier as `× 2.744 (1.4 ^ 3 victims counted)`, whole points). The judge signs (drawn pad, name prefilled; the logged-in submit is recorded too), then **Hand the tablet to the captain →** opens the full-screen captain view (D13): score, at most eight plain lines, "You have 1 minute to read this and sign. By signing you accept the score for the whole team", a pad of at least 220 px, a name field, **I agree** / **I do not agree** (no default; the second needs a comment), *Sign*, *Back to the judge*, *Captain cannot sign now…* (reason; status `Scored`). Anything unset that matters is flagged on top ("1 stretch has no checkpoint answer") with a link. A change after signing clears the captain's signature.

## Data model (a sketch; migration-free, see the end)

**Layout** (`RescueRuleSetVersion.layout`, JSON, `{"format": "rcj-judge-layout", "version": 1}`):

```jsonc
{
  "graph_hash": "9f3c…",                      // the graph this layout was made for
  "inputs": {                                  // one entry per graph input node id
    "in_gap":        { "mode": "map",  "element": "gap" },
    "in_exit":       { "mode": "side" },
    "in_showed_up":  { "mode": "start", "legacy": true },        // set when the run starts
    "time1":         { "mode": "clock" },                         // filled by the run clock
    "in_stretches":  { "rows": "stretches",                       // one row per checkpoint
                       "fields": { "tiles": "map",
                                   "lop":     { "by": "judge", "mode": "side" },
                                   "reached": { "by": "judge", "mode": "side", "legacy": true } } },
    "list1":         { "rows": "last_stretch", "fields": { "tiles": "map", "lop": { "by": "judge", "mode": "side" } } },
    "in_order":      { "rows": "added", "limit": { "kind": { "live": "map.live_victims", "dead": "map.dead_victims" } },
                       "fields": { "kind": { "by": "judge", "mode": "side" } } },
    "in_victims":    { "rows": "element:victim",                   // Maze
                       "fields": { "type": "map", "state": "map", "tile": "map",
                                   "scored": { "by": "judge", "mode": "map" },
                                   "kits":   { "by": "judge", "mode": "side" } } }
  },
  "steps": [
    { "id": "s1", "title": "Along the path", "kind": "sequence",
      "over": [ { "input": "in_stretches" },
                { "input": "list1", "as": "last", "also": ["in_order", "in_exit"] } ],  // the round with the evacuation zone
      "fields": ["lop", "reached"],
      "highlight": true, "show_elements": true, "ask_on_no": true }
  ],
  "effective": { "from_round": 3 }              // D24: which runs get this version (set on save)
}
```

`element` names a kind of the league's catalogue; `rows` is one of `stretches`, `last_stretch`, `added`, `element:<kind>`; a field source is `"map"` or `{by: "judge", mode: "map"|"side"}`; `legacy` is the value used when a stored run has no entry. `also` puts more inputs into that round (D19). There is no `stop_when` (D18).

**Map** (`RescueMap.definition`, unchanged for the built-in kinds, so CMS import/export keeps working): tile flags as today, plus `markers: [{id, tile, label}]` for custom markers and `tile.floating` (Maze). **Element ids** are stable: `<kind>@<x>,<y>,<z>#<n>` (n: the visit on a path tile crossed more than once, or the row of a weighted item). The evacuation zone's stretch is `EvacuationAreaLoPIndex`, as today.

**Judge input** (`RescueRun.judge_log`, version 2; today's log is read once more for re-scoring and then dropped):

```jsonc
{ "v": 2, "layout": "<rule version id>",
  "start":  { "checks": { "team": true, "robot_photo": true, "team_photo": true, "flagged": [] }, "advanced_at": "…" },
  "clock":  { "started_at": "…", "start_correction": { "minutes": 3, "reason": "…" }, "ended_at": "…", "seconds": 287 },
  "inputs": {                                       // what the judge entered, keyed by input id
    "in_gap":       { "gap@1,0,0#0": true },        // ticks: element id -> done
    "in_stretches": { "cp:1": { "lop": 0, "reached": true }, "cp:2": { "lop": 1, "reached": false } },
    "list1":        { "last": { "lop": 2 } },
    "in_order":     [ { "kind": "live" }, { "kind": "live" }, { "kind": "dead" } ],
    "in_exit": false, "in_lop": 2 },
  "events": [ { "seq": 17, "t": "…", "op": "set", "input": "in_gap", "row": "gap@1,0,0#0", "value": true },
              { "seq": 21, "t": "…", "op": "run_end", "row": "cp:2" } ],   // expands to later rows reached=false; one Undo
  "signatures": …, "signed_score": 420, "breakdown": …, "earned": … }       // signed_score: what the captain saw (D21)
```

**From judge input to `run_value`** (`rescue/judge/values.py`, replacing the league adapters): for each graph input node, take its layout entry: a `ticks` input becomes one `{done}` row per placed element of its kind in path or key order (weighted items repeat); a `tick`/`count`/`capped` takes the entered value; `time` takes the clock's seconds (or the corrected time); a `list` takes its **rows from the row source** (checkpoints cut the path; placed victims; judge-added) and merges, per field, the value **from the map** (tiles in the stretch, victim type and state, floating tile) with the value **from the judge** (by row id). The result is `{input node id: value}`, which is exactly what `evaluate()` already reads. A value for an unknown element id, a row that does not exist or a value outside the field's limits is `InvalidJudgeLog`, as today. The league adapters shrink to the **row builders**. The prototypes do the same in `values.js`, and their scores equal the Python evaluator's on the sample runs.

**Run state and signatures.** `RunSignature(run, role, name, image, signed_at)` (role `judge` or `captain`; a small PNG of the drawn signature; the captain's row may instead hold `reason`, and holds `agrees` and `comment`). Run status: `pending` → `running` (Start) → `scored` (Submit) → `signed` (both signatures); `no_show` from the start screen. A rule re-score never touches `signed`, as today. A changed score after the captain signed deletes the captain's row.

**Sync API** (judge pages only, the judge's session): `GET judge/runs/` (list + which bundles are fresh); `GET judge/runs/<id>/bundle` (run, team, photos, layout, graph, map rows, the draft); `PUT judge/runs/<id>/draft` (events from sequence number n; idempotent; answers the highest stored seq; `409` when another device changed the run); `POST judge/runs/<id>/submit` (inputs + signatures; the server recomputes and answers the authoritative score).

## Offline and flaky wifi: what is saved when

| Moment | Where | When |
|---|---|---|
| Run list opens | Tablet cache | The next three bundles (run, photos, layout, graph, map) are fetched; rows say Ready offline; persistent storage is requested |
| Each tap, step, confirmation, clock start/end | Tablet (IndexedDB), as an event | Immediately, before the screen updates |
| Same | Server draft (`PUT draft`) | Within ~2 s, and again when wifi returns |
| Start (advance) | Tablet, then server | Pins the rule version, sets `running`; works offline from the bundle |
| Score pre-calculation | Browser | On every change, from the JavaScript evaluator and the bundle's graph (D12) |
| Signatures | Tablet | When drawn |
| Submit | Server | Needs wifi: offline it is queued and the run stays open on the tablet until the server confirms; logging out is blocked while anything is unsent |
| No show | Tablet, then server | Offline: queued the same way |
| Two devices on one run | Server | The second `PUT` gets `409`; the page says another tablet has the run |

**The header pill has six states**: *Saved on the server · 14:32:07*; *Saved on this tablet · waiting for wifi (3 changes)* (shown only after 10 s without a connection, so it does not flicker); *Offline · everything is kept on this tablet*; *Submitted · waiting to send to the server*; *Another tablet has this run*; **and *Not saved · this tablet cannot store the run. Do not close this page*** (storage failure; Safari may delete storage of a web page that is not installed, so the page asks to be installed and for persistent storage). A run is never lost by a reload: the tablet's copy is the source until the server's seq is at least as high.

## When the rules or the map change after runs were judged

- **Rules** (graph or layout): a new version. A run keeps the version it started with (D14); the judge screen of a started run renders from its pinned version. The rule set page lists the runs that could be re-scored under the new version (the existing Re-score page) with the inputs they lack, filled by `legacy`; signed runs stay locked. Removing an input from the graph shows "input removed" in both tools; judged runs keep the stored value.
- **Which runs get a new version** (D24): saving asks when runs exist: "12 runs were judged on version 3 and keep it. 4 runs of round 2 have not started: use version 4 from round 3 (recommended) / use it now". The choice is stored as `effective.from_round`.
- **Layout only** (moving an input to another step, changing how it is entered): same new version; it changes no score.
- **Maps**: a map with judged runs is locked (existing rule, D15). Duplicate it to change it. Element ids are never reused for another kind on the same map.
- **Builder checks** run again when the layout version changes.

## Accessibility

- **Targets** 48 px in judge mode, 56 px for the main controls (steppers 76 × 56, Yes/No full width 56 px, element toggles 56 px, map chips 52 px). The review measured 44 px as below the 9.6 mm that research on repeated taps asks for. On a phone the map's chips turn into dots and the panel carries the 56 px toggles.
- **Contrast** Filled orange uses `#c24814` (5.0:1 with white, #596); chips are dark text on white; done chips white on `#15803d` (5.0:1); text is `--ink` or the ok/warn/danger text tokens. **Never colour alone**: ticks show a check mark and the word, round dots show ✓ / ✕, pills have words. A 7:1 contrast is the aim for text on tinted rows in bright halls. Dimmed map tiles keep full-strength chips.
- **Focus** a 3 px blue ring on every control; toggles are buttons with `aria-pressed`; steppers announce their value (`aria-live`); the sync pill, the score and the builder's counts are live regions; the clock is announced at the minute and at the limit.
- **Organizer tools** targets at least 32 px (24 px is the floor, WCAG 2.5.8), text on tinted fills 4.5:1; the map grid is keyboard operable (arrows, Enter); reordering keeps focus and announces the result; the designer's changes can be undone.
- **Zoom and text** layouts survive 200 % text; nothing needs a precise drag, a long press or a gesture (undo is a button); the signature pad has a typed-name fallback.
- **Motion** none that carries meaning; reduced motion respected.

## Responsive matrix

| Screen | Tablet landscape 1280 × 800 | Tablet portrait 800 × 1280 | Phone 390 | Desktop 1600 |
|---|---|---|---|---|
| Run list | table | table | cards | n/a |
| Start | checks left, clock right | clock first, then checks | clock first, 88 px thumbs | n/a |
| Line scoring | map + panel | map fixed on top, panel scrolls | panel first (path list), map below as overview | n/a |
| Maze scoring | whole map + panel (selected tile on top) | map above panel | tabs, panel first | n/a |
| Simulation | two columns | one column | one column | n/a |
| Summary | items + score; captain view full screen | score first | score first | n/a |
| Map builder, designer | stacked cards | stacked cards | to-do and checks only | three columns |

The phone is built to **finish, correct and collect signatures**; scoring a whole run on it works (path list first) but is not the design target (Open question 7).

## Assumptions

- A1. The clock limit is the Time input's `limit` (bundled Line and Maze: 300 s; the rules say 8 minutes, the prototype shows 8:00; Open question 2).
- A2. Every judge account sits on its runs through `RunPerson` as today; the run list is those rows.
- A3. Tournaments with inspections show the existing gate; a blocked robot blocks advancing, as `inspection_gate` does.
- A4. Robot and team photos exist from the inspection record (`inspection.Photo`: a robot slot and the team photo); a missing one shows "No photo" and can only be flagged. A tournament with no inspections shows only the team name check.
- A5. A tablet is on the venue wifi most of the time; a run is judged on one device.
- A6. No production data: layouts and map markers are folded into the initial migrations (`rescue/migrations/0001_initial.py`); no data migration (AGENTS.md; no production yet, Portainer and local demos are wiped).
- A7. The 2026 Line rules apply as written; a regional tournament's local rules may differ, which is why the evacuation zone round, the 5.5.5 behaviour and the exit bonus come from the graph and the map, not from the screen.

## Critiques and what changed

Two reviews by the ui-ux-designer agent (full texts next to the prototypes: `critique-judge-flow.md`, `critique-builder-designer.md`).

**Judge flow review** (verdict: a judge can use it; the biggest risk was a rule that does not exist):

| Finding | Change |
|---|---|
| "No" at a checkpoint closed all later stretches; the rules (5.5.5) let the robot proceed after three failed tries | D18: the judge answers *moved on* / *run ended here*; only the second closes later stretches; the designer setting is gone |
| The evacuation zone was a separate tab after all stretches (5.6.8 puts it in a stretch) | D19: it is in the last round with the exit; lack of progress there says it lowers the multiplier |
| Clock: Pause and Reset (a Reset wiped a running clock), no end of game, a stopped clock looked like a running one | D9: no Pause, no Reset; End of game; status flag; scheduled time and lateness; a logged start correction |
| "Check and sign" was the loudest button during the run | D20: End of game is primary until pressed |
| Map chips 44 px, steppers clipped, Yes/No overflowing, ticks outside the current stretch silent | 52 px chips, full-width 56 px controls, toast naming the stretch, 4 px current-stretch frame, tile taps no longer move the stretch (D7, D8, D17) |
| Captain pad two screens down; "agrees" preselected; a misleading −15 row; no rule for edits after signing | D13: full-screen captain view, no default, clean breakdown, edits clear the captain's signature |
| Start screen invites rubber stamping; "wrong team" only flagged | "Another team is here" opens that run; the other reasons flag without blocking (kept: the organizer asked for four confirmations) |
| Offline pill missed three states | Six states, 10 s delay, run-list banner, persistent storage, logout blocked while unsent |
| Colour carried reached / not reached; wording drift (Crossing, Bump) | ✓ / ✕ in the dots, full words everywhere |
| Phone: footer one word per line, tabs, clipped controls | Footer fixed; Line phone is panel first; Maze keeps tabs |
| Maze: blue tile tap could only be undone in the panel; Simulation "Use for time" copied the real clock | Tap adds a visit with a toast and Undo; Simulation time is typed |

**Not taken from the review, and why:** (a) *start the clock automatically at the scheduled time*: organizers asked for the judge to start it, and real schedules slip; the scheduled time and lateness are shown and the start can be corrected with a reason (Open question 3); (b) *drop the judge's drawn signature for the logged-in submit*: the organizer asked for both to sign; the submit is recorded too (Open question 4); (c) *one identity check instead of three confirmations*: the organizer asked for each with "That's correct".

**Builder and designer review** (verdict: five minutes for the bundled sets; not 20 minutes without help for a changed rule set; the split between two tools is the risk):

| Finding | Change |
|---|---|
| "Stop at the first checkpoint not reached" is a scoring rule dressed as a display setting, default on | Removed (D18) |
| Two tools edit one layout; two to-do lists and two "done" states disagreed | D22: one shared inputs list, one count, scope in the heading, two plainly named saves. The review's stronger fix (all per-input decisions in the rule set's Judge screen tab, the builder only places) is Open question 1 |
| About 15 terms; graph words (`ticks`, `list`) on screen | D23: one question per input, plain answers, no graph type words |
| One-tap fixes jumped out of view; marker named twice; "No input yet"; "New in the proposed rules" | Fixes state their effect and show a highlighted row with Undo; the marker takes the input's name; the other two are gone |
| Inputs card 900 px tall, facts repeated three times, 2.57:1 badges, 17–22 px targets | One line per input, expand on click; the scoring table and per-element checks deleted; contrast and targets fixed |
| Read-only element kinds as disabled palette buttons; check-box chips in the builder | Out of the palette with one explanatory line; labelled tags; Start/Exit/Wall belong to Tiles mode |
| Designer: focus lost after moving a step, no Undo, no way to move an input between steps, Reset one click | Focus kept and announced, Undo/Redo, *Move to step ▾*, Reset in a menu with confirmation |
| Preview at 0.3× unreadable | The side panel of the selected step at 1:1 |
| Check severities and wording ("so the judge cannot score it" is false) | Must fix / To do / Note pills, accurate text, folded passes, checks are buttons |
| Locked map and versions: fairness across a round invisible | D24 and the save dialog; Duplicate map inside the alert |
| Keyboard: placing needed a mouse | Focusable tile grid, Enter places, tile inspector list; live regions |
| Missing states | No maps, input removed, save conflict shown; the league tabs and rationale text removed |

## Open questions

Each has the call made in this design and my recommended answer.

1. **One tool or two?** The review recommends the rule set's *Judge screen* tab as the only place for every per-input decision (how the judge enters it, links, modes, steps), with the map builder only placing elements. You described the builder as the place where links are made, and this design keeps that with a shared list. *Recommended:* take the review's version (the controls move, nothing new is built; the to-do and scope problems disappear). Cost: M, absorbed into slices S3/S4.
2. **The run limit.** Line and Maze 2026 graphs say 300 s for the Time input, the rules say 8 minutes (480 s); Simulation says 600 s. *Recommended:* set Line and Maze to 480 in the bundled graphs; the clock and the No-show limit read the Time input.
3. **Who starts the clock?** Rule 5.3.4: the game begins at the scheduled time even if the team is absent. *Recommended:* the judge starts it (as you described), with the scheduled time and lateness shown and a logged correction; an automatic start at the scheduled time as a later tournament setting.
4. **Judge signature.** You asked for both to sign. *Recommended:* keep both drawn in the first version; the judge's logged-in submit is recorded either way, so dropping the judge's drawing later costs nothing.
5. **"Not correct" on the start screen.** *Recommended:* it flags for the head judge and does not block; "Another team is here" opens that team's run.
6. **A signed score that differs from the server's.** *Recommended:* flagged for the head judge, both numbers kept until they decide (D21).
7. **Is the phone for scoring?** *Recommended:* supported (panel first) but designed for finishing, correcting and signatures.
8. **Rules changed mid-round.** *Recommended:* runs not yet started in the current round keep the old version; the new one from the next round, "use it now" explicit (D24).
9. **Who maintains the layouts?** *Recommended:* the Rescue committee ships layouts with the library rule sets; local organizers mostly place elements and rarely edit the flow.
10. **"Next to the map" for elements (gaps, ramps)?** *Recommended:* keep it as a choice in the input's detail, not a toggle on every row; ticks default to On the map.
