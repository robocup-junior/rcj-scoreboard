# Rescue rule sets as graphs (design)

> **Superseded in part (tests):** the whole-rule-set parity tests, the legacy oracle (`rescue/tests/oracle/`), `rule_parity.json` and the per-set scoring tests were removed afterwards: the bundled rule sets are the rules' own data, and the tests keep only a load / check / dry-run smoke test for them (`rescue/tests/test_rules_graph_library.py`).

> **Superseded in part (format version 3):** the node catalogue below was replaced by generic math nodes, decided in [2026-12-08-rescue-rule-graph-math-nodes.md](2026-12-08-rescue-rule-graph-math-nodes.md). The Rescue-specific nodes (Points per, Deduction, Bonus, Fixed points, Factor fixed/count/list, Floor, Ceiling, Rounding, Condition, Table, Row count) are gone; a wire carries a number or a yes/no, and a List gives columns. The intent, goals and the editor design below still hold. The current format is version 4: the "Version 4" section of the format doc.

Supersedes the form editor of PR #592. Branch `feat/rescue-rules-graph`, started from `feat/rescue-rules` (#592); the new PR says "Supersedes #592", and #592 is closed when it opens.

Format: [2026-12-05-rescue-rule-graph-format.md](2026-12-05-rescue-rule-graph-format.md). Plan: [../plans/2026-12-05-rescue-rule-graph.md](../plans/2026-12-05-rescue-rule-graph.md), whose "Findings against the design and the code" section is **Resolved in the plan** (evacuation wiring, the 9 bundled rule sets, dropped `filledBy`, unwired line/maze time, oracle parity, old-format rows, breakdown readers).

## Intent

Organizers and the Rescue committee should be able to build today's rules (Line, Maze, Simulation 2026) and new rule sets without code. Today a rule set is a fixed structure filled in through a large form, and the engine applies its parts in a fixed order. That covers the current rules but not much else. The rule set becomes a **graph**: input nodes for what the judge records, calculation nodes, one Final score node, joined by typed links. The order of scoring follows the wiring. The graph describes the rules only: what is recorded, the values, and how they combine. How the judge screen looks (panels, placement, help texts, states) is not part of the graph; the later judge-screen designer links its panels to the graph's input nodes.

## Goals

- A rule set template stores a graph. Editing a template shows the graph inside the existing rule set pages; details go into small pop-up forms on nodes and links. The big form editor is removed.
- Line Entry 2026 and Simulation 2026 are rebuilt as graphs and score exactly as the rules define (see Arithmetic). Line 2026 and Maze 2026 are the graphs as built in the rule builder (Line 60 nodes and 67 links, Maze 79 nodes and 107 links), read with fixed assumptions and scoring differently from the old implementation: see "Bundled Line 2026 and Maze 2026" in [2026-12-08-rescue-rule-graph-math-nodes.md](2026-12-08-rescue-rule-graph-math-nodes.md).
- A live graph check refuses or flags graphs that can't be scored.
- Judging with the converted Line, Maze and Simulation rule sets keeps working on today's judge screens.

## Non-goals (later PRs)

- Generating the judge screen from the input nodes (with the judge's states and a starting template) and the map builder. Until then, a new input that today's judge screen can't record stays empty during a run; the graph check notes it and does not block. The map editor is also later: it will read the graph's input nodes.
- Free-form expressions or scripting inside nodes.

## Anti-goals

- A graph that saves but can't be scored (judging must never 500 on a saved rule set).
- Losing what #592 built: rule set library, versions, stage links, judging and re-scoring with rule sets, tournament copy, "Score corrected by hand: kept".

## Decisions (made with the user)

1. **Graph replaces the form editor.** Nodes and links open small pop-up forms; nothing else edits a rule set.
2. **New PR from #592's branch**, #592 closed as superseded.
3. **Judge screen later, and not in the graph.** Input nodes carry only what the rules need (kind, name, limits). They hold no judge-screen layout, help text, group, order or state, and the editor has no judge-screen preview. Linking input nodes to today's judge-screen fields happens automatically (see `binds`); new inputs stay empty until the judge-screen designer links them to its panels.
4. **Lack of progress in the evacuation zone is its own judge input** for the evacuation multiplier, separate from the per-stretch lack of progress that lowers tile points. A rule set that wants them counted together wires both into a `sum` node.
5. **Arithmetic: exact, with a rounding node.** All factors are exact (thousandths), the engine computes with exact fractions, and Line 2026 has a visible `rounding` node (half up) before Final. The official Line 2026 rules (5.6, items 6–12) define the field score as `(line tracing score + exit bonus) × evacuation multiplier` with factors 1.4, −0.05 per evacuation lack of progress, never below 1.25, and say nothing about rounding; rounding to whole points half up keeps the stored whole-number score. Scores can differ from the old CMS by 1 point only where its floating point crossed a .5 boundary.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| Graph as a view over the schema-1 format | Cheap, but limited to the fixed order; not open enough for new rule sets | Rejected |
| **Graph is the stored format; new engine evaluates along the wiring; judge screens stay, bound by input node** | Open; parity provable; judge screen work deferred | **Chosen** |
| Graph + generated judge screen in one PR | Most open, roughly twice the size, touches live judging | Deferred to later PRs |

## Storage format

The candidate format from the spike (`project-map/rules-visual-prototype/graph-format.md`, version 1) is the starting point: `{format: "rcj-rule-graph", version, name, league, nodes[], links[]}`. Nodes have `id`, `type`, `label`, `settings`, `pos`. The spike's `screen` block (group, help, state, order) is dropped. Links have `id`, `type`, `from {node, port}`, `to {node, port}`, `settings` (optional label, cap). Settings are integers only (factors in thousandths). Unknown settings keys are kept; a reader refuses a higher version; node types are never repurposed.

Changes to the spike format:
- Drop `factorList.arithmetic` (always exact).
- The lack of progress of the stretch that contains the evacuation zone becomes its own `count` input for the multiplier (decision 4, `binds: line.lops_evac`), filled from the judge screen's existing slot for that stretch. The stretch rows of the per-tile `list` keep their own lack-of-progress field (`binds: line.lops_section`), which for that stretch is the same slot, so its tile points still drop. The exit bonus's −5 per lack of progress reads a third bound count, `line.lops_total` (today's total of the per-stretch list). Same scores as today, no slot counted twice; see "Settled after the builder check".
- Each input node gets `binds`: the name of the judge-screen field that fills it today (`line.lops_section`, `line.lops_evac`, `line.exit`, `line.showed_up`, `line.victims`, `maze.lops`, `maze.misidentifications`, `maze.exit`, `maze.tiles`, `maze.victims`, `sim.score`, `sim.time`, …), or empty for a new input. `binds` is never edited in the graph: the bundled graphs ship with it set, and a node keeps it when copied or edited (its kind must still fit the field, else it's cleared and the check notes it). Users never see or choose it in the pop-ups.

The graph replaces the schema-1 `definition` on `RuleSetVersion`; the field keeps its name, so the model's fields don't change. `rescue/migrations/0001_initial.py` does change: the rule set tables are folded into it. Existing rule sets in already-migrated databases are not converted: no production yet, so Portainer and local demos are wiped (Merge Danger); until then, judging refuses an old-format rule set with "no scoring rules yet" instead of failing. All seven bundled rule sets ship as graphs: Line, Maze and Simulation 2026, Line Entry 2026, and the three Technical Challenge sets.

## Node and link catalogue

As in the spike: input nodes `tick`, `ticks`, `count`, `capped`, `list`, `time` (output only); calculation nodes `fixed`, `pointsPer`, `deduction`, `bonus`, `sum`, `rowCount`, `table`, `compare`, `condition`, `floor`, `ceiling`, `rounding`, `factorConst`, `factorCount`, `factorList`, `multiply`; one `final` (inputs only: `score` 1..1, `raw` 0..1, `time` 0..1). Link types `points`, `count`, `yesno`, `factor`, `list`, `time`; a link joins ports of the same type only. Every port declares direction, type and cardinality (`min..max`), shown on the node.

The rule set has no map items. The graph says only what the judge records (input nodes) and how it scores; which inputs are placed on a map and which are a number box is for the later map editor, which lists the graph's input nodes and decides there. What stays tied to the rule set (not free): the rescue-order logic inside `factorList` (right zone, dead after all live). It is a setting on its node, not a separate node. Line Entry's one ramp per run of tiles is not a graph setting: it comes from the league. (Version 1 graphs named a map item on each tick input, a source for each list's rows and a "filled in by" for each list field; version 2 dropped them. Stored graphs of an older version are not converted; they are rebuilt.)

`factorCount` (factor to the power of a count) is the one node with no schema-1 equivalent; it gets its own tests against hand-computed values.

## Graph check

Live in the editor and on Save (Save refuses errors): not exactly one Final; wrong direction or type; an input port below `min` or above `max`; a cycle; a calculation node that doesn't lead to Final; a setting naming a missing or wrong-kind list field; an empty table; a missing floor/ceiling value. Notes (don't block): an input node nothing scores; an input with no `binds` (judge screen can't record it yet). Each problem names its node, link and field, and the pop-up shows it under that field. Wiring is refused up front by the same rules. Save also dry-runs the engine on sample runs (as #592's `validate` does) and refuses at the failing node.

## Engine

`rescue/rules/` gets a graph evaluator in Python: topological order from the wiring, exact fractions throughout, a link's cap applied on the way. It returns score, raw score, time and a per-node breakdown (stored in the judge log as today, JSON-safe). The schema-1 engine and the form editor are deleted once every caller uses the graph.

Adapters turn a judge log from today's judge screens into the run inputs keyed by input node id, via `binds`. The Line adapter fills `line.lops_section` per stretch row, `line.lops_evac` from the evacuation slot and `line.lops_total` from the sum of the per-stretch list.

## Editor (inside the existing rule set pages)

The rule set page keeps its list, versions, library and "used by" parts. Edit opens the graph canvas in the page's existing layout (not a separate app): palette, canvas and the live problem list. Clicking a node or link opens a small pop-up form with only rule settings (name, values, limits, link type); there are no judge-screen fields. Save stores a new version as today. Keyboard and screen-reader access as settled below. The spike's `graph.html` and `graph-engine.js` are the reference; the builder decides whether to port them to the app's JS conventions or rewrite.

### Settled after the builder check (my calls, marked for the user)

- **Final is a whole number.** The stored score stays an integer. If the value reaching Final can have a fraction (any `factor` or division upstream) and no `rounding` node sits before Final, the graph check refuses it ("add a rounding node"). Maze and Simulation 2026 are whole numbers throughout and need no rounding node.
- **Half up means toward +∞:** `floor(x + 1/2)`, as today's engine and the CMS do (−2.5 → −2, 2.5 → 3).
- **Evacuation lack of progress, no judge-screen change, parity kept.** Today the evacuation count is `lops[EvacuationAreaLoPIndex]`, one slot of the per-stretch list (`rescue/rules/adapters/line.py:150-181`), and in real maps that index is the last stretch's own slot (`static/js/rescue_map_editor.js:196`). The converted Line Entry 2026 graph (Line 2026 is built differently, see above) wires `line.lops_evac` only into the `factorList`; the stretch rows keep their own slot for tile points; the exit bonus reads `line.lops_total`. Wiring the evacuation input into the stretch table as well would count that slot twice. A future rule set can combine them with a `sum`. The judge screen is unchanged.
- **Unbound inputs during a run:** tick = no, count / capped = 0, list = no rows, time = none. `factorList` with no counted entries gives ×1, `multiply` with no factors leaves points unchanged. The engine never raises on these.
- **No float anywhere:** `factorCount` raises an exact fraction to a whole power; `factorList` has no arithmetic setting.
- **Parity record:** before the schema-1 engine is deleted, the random runs and their #592 scores are generated once and committed as fixtures; the parity test then compares the graph engine with the fixtures, so it survives the deletion.
- **Keyboard and screen readers:** every editing step is reachable without a mouse: add a node from the palette, select a node or link, open its pop-up, edit and close it, connect ports through a "Connect to…" choice in the pop-up (the keyboard alternative to dragging), move through the problem list to the node it names, save. Dragging nodes to arrange them is mouse-only.
- **Judge log:** the per-node breakdown stores exact values as `{"n": …, "d": …}`; the run's score, raw score and time stay integers. Readers of the breakdown are updated in this PR.

## Verification

- Parity: the converted Line Entry and Simulation graphs score like #592's engine on 300+ random runs each, except Line cases where the old float path crossed a .5 boundary (listed and explained in the test). Line 2026 and Maze 2026 were rebuilt by hand (hand-computed tests), and the Technical Challenge sets have no adapter, so they have no parity test.
- Rules tests: hand-computed Line examples from the 2026 rules (multipliers 1.4/1.35/1.3/1.25, dead after live, exit bonus floor), Maze examples, `factorCount`.
- Graph check: one test per error and note.
- Judging and re-scoring with graph rule sets (unit + browser), tournament copy, versions, re-score keeps hand-corrected scores.
- Browser: build a small rule set from nothing in the editor, wire it, see a problem, fix it in a pop-up, save, judge a run with it.

## Left to the builder

Field and module names; whether the canvas is SVG or HTML; the exact pop-up layouts (following docs/DESIGN.md); how the palette groups node types; the sample runs used by the dry run; splitting files to stay under 1,000 lines.
