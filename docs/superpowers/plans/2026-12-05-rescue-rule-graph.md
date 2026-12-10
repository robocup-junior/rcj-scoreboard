# Rescue rule graph Implementation Plan

> **Superseded in part (tests):** the whole-rule-set parity tests, the legacy oracle (`rescue/tests/oracle/`), `rule_parity.json` and the per-set scoring tests were removed afterwards: the bundled rule sets are the rules' own data, and the tests keep only a load / check / dry-run smoke test for them (`rescue/tests/test_rules_graph_library.py`).

> **Rule graphs are not migrated (format version 4):** the format is at version 4 (Ticks has no settings), `rescue/rules/graph/upgrade.py` was deleted, only the current version is read and a rule set of another version is rebuilt in the rule builder. The Rescue Line, Maze and Simulation 2024 sets and `perRun` / `countAs` mentioned below are gone; Line Entry's one ramp per run comes from the league.

> **Superseded in part (format version 3):** the node catalogue the tasks below build (`pointsPer`, `table`, `factorList`, `condition`... with their points/count/factor/list/time wire types) was replaced by generic math nodes (Number, Add, Round, Compare, If, Sum, Look up...) and two wire types, number and yes/no. The package layout, the server-owned editor and the browser tests still follow this plan, with the new nodes. See `docs/superpowers/specs/2026-12-08-rescue-rule-graph-math-nodes.md` and the format doc's "Version 4".

> **Superseded in part:** map items were removed from the rule set afterwards (graph format version 2). `rescue/rules/map_items.py` no longer exists, the input type `tickMap` is `ticks`, and `mapItem`, a list's `rows` source and a list field's `by` are gone; the tasks below describe the first build. See the design and format docs.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the schema-1 rule set definition, engine and form editor with a stored rule graph, a Python graph evaluator, a graph check, adapters keyed by `binds`, and a graph editor inside the existing rule set pages.

**Architecture:** A rule set stores one JSON graph (`format: "rcj-rule-graph"`). A new package `rescue/rules/graph/` holds the format, catalogue, check, evaluator and dry run; adapters turn a judge payload into run inputs keyed by input node id through `binds`. Parity with #592 is fixed by fixtures generated from the schema-1 engine before it is deleted. The editor keeps all rule logic on the server (catalogue, check, `can_connect`, settings reading) and the browser only draws, drags and posts the draft.

**Tech Stack:** Django 6 / Python (`fractions.Fraction`), plain JS in `static/js` (no build step), Django templates, `<dialog>`, pytest, Playwright (`tests/browser`).

**Spec:** `docs/superpowers/specs/2026-12-05-rescue-rule-graph-design.md` (every decision there is final). Format reference, copied into the repo by Task 1: `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`. Spike (throwaway, outside the repo, read-only reference): `C:/Users/stefa/Documents/RoboCup/project-map/rules-visual-prototype/` (`graph-format.md`, `graph-engine.js`, `graph-data.js`, `parity/make_cases.py`).

## Global Constraints

- Worktree `C:/Users/stefa/Documents/RoboCup/rcj-rules-graph`, branch `feat/rescue-rules-graph`. Use absolute paths there.
- A source file is at most 1,000 lines (`scripts/check_file_size.py`, CI). New code goes in its domain package (`docs/ARCHITECTURE.md`): graph logic in `rescue/rules/graph/`, adapters in `rescue/rules/adapters/`. A package's `__init__.py` is empty; imports are absolute.
- No new migration file. `RescueRuleSet.definition` and `RescueRuleSetVersion.definition` keep their names and become the graph; the model fields do not change, so `0001_initial.py` is untouched and `makemigrations --check` must stay clean.
- Settings are integers only (factors in thousandths); no float anywhere in scoring. Exact `Fraction`. Half up is `floor(x + 1/2)` (toward +∞: −2.5 → −2, 2.5 → 3).
- The graph holds rule data only: input nodes carry kind, name and limits. No `screen` block (group, help, state, order), no judge-screen preview, no judge-screen fields in any pop-up. `binds` ships in the bundled graphs, is never shown or edited, survives copy and edit while the node type still fits the field, else it is cleared and the check notes it.
- A reader refuses a `version` higher than 1; unknown settings keys are kept; node types are never repurposed.
- The stored run score, raw score and time stay integers; the breakdown stores exact values as `{"n": …, "d": …}`.
- Judging must never 500 on a saved rule set.
- Local checks: only the test files you create or change, `ruff check`, `ruff format --check`, `makemigrations --check`. Browser tests: `scripts/browser-tests.sh` through a temporary LF copy with unique container names (`rcj-browser-tests-*`, `rcj-browser-pg-*`, `rcj-browser-net-*`), removing leftovers afterwards. Keep the `rcj-test-uvcache` and `rcj-test-venv` volumes.
- UI follows `docs/DESIGN.md` (buttons, forms, alerts, `{% card %}`, writing style). Browser pop-ups use `<dialog>` like `static/js/dialogs.js`.
- Commit messages are Conventional Commits (`feat(rescue): …`). The PR says "Supersedes #592" and its Merge Danger says Portainer and local demos need a wipe (old schema-1 rule sets are not converted).

## Review Focus

Inputs and conditions the spec implies but no feature task exercises. Each has its test in the named task.

1. **A rule set still stored in schema 1** (an already-migrated database): the rules page, the judge page and the editor must not 500. Judging says "This stage has no scoring rules yet"; the editor opens an empty graph with a notice. (Task 11.)
2. **Junk judge payloads against any graph**: negative, huge (`10**18`), string and missing lack of progress. Scoring returns at once and never raises; `factorCount` with a huge count must not hang (counts above 1000 act as 1000 in a factor from a count). (Tasks 4 and 7.)
3. **A garbled graph posted to check or Save** (not a dict, `nodes` not a list, unknown version, links to nothing, 5,000 nodes of noise): a 400 with a sentence, nothing stored, never a 500. (Tasks 2 and 13.)
4. **Only moving a node** (`pos` changes) must not make a new version nor a "N runs to re-score" prompt. The content hash ignores `pos`. (Task 11.)
5. **An input bound to a field of another kind** (`line.exit` on a count node) and **inputs the judge screen cannot record**: the bind is cleared with a note, the graph still scores with the defaults (no, 0, no rows, no time), and a wired time input with no value gives time `None`, not 0. (Tasks 3, 7 and 2.)

## Findings against the design and the code (Task 1 records them in the format doc)

- **Line evacuation wiring cannot be literal.** The spec wires the evacuation count into "the stretch's per-tile table", but `table` takes a list, not a count. And in real maps `EvacuationAreaLoPIndex` equals the checkpoint count (`static/js/rescue_map_editor.js:196`), which is the *last stretch's own slot*, so a graph that sums the stretch lists and the evacuation input counts that slot twice (the spike's graph does; its parity cases never shared the slot). Resolution used by this plan: the stretch rows keep `lop` = their slot (so the evacuation stretch's tile points drop, as today); `line.lops_evac` feeds only the `factorList`; the −5 per lack of progress reads one more bound count, `line.lops_total` (every slot, exactly today's `_counter_total`). Exact for every map the oracle tests generate, including slots past the last stretch. The alternative (two row fields, no total) loses lack of progress on malformed maps whose index is beyond the last stretch.
- **The bundled library has 7 rule sets, not 3**: Line Entry 2026 (a default for Line Entry stages), and the three Technical Challenge sets. All must become graphs once the schema goes. Entry's one ramp per run of tiles (today's `count_unit: consecutive_run`) is decided from the league (`wanted_variant(stage) == "entry"`), not by a graph setting.
- **`filledBy` on `count`** (spike) is judge-screen/source information; dropped. `binds` carries it.
- **`final.time` for Line and Maze is unwired**: their adapters never set a time; the spike wired a time input and only matched because its fixtures invented times.
- **Parity vs the oracle**: `rescue/tests/oracle/legacy_scoring.py` (3,000-seed differential test) is independent of the schema-1 engine and stays; it is the strongest end-to-end check and is pointed at the graph pipeline, with the float-boundary exceptions listed.
- **Old-format rows**: nothing converts them; `rule_set_for` refuses them (Review Focus 1).
- **Breakdown readers**: only `preview.try_it` reads the breakdown. "Try these changes" and the per-element map counts are kept (adapted); losing them would be a regression of #592.

## File Structure

Create:
- `rescue/rules/graph/model.py` — format constants, `empty_graph`, `read`, accessors, `canonical`, `normalize_binds`.
- `rescue/rules/graph/units.py` — `to_milli`, `from_milli` (moved from `editor.py`).
- `rescue/rules/graph/catalogue.py` — link types, node types, ports, `can_connect`, `describe`.
- `rescue/rules/graph/check.py` — `Problem`, `check`.
- `rescue/rules/graph/evaluate.py` and `rescue/rules/graph/nodes.py` — evaluator; per-node functions (the table, list and factor nodes live in `nodes.py`).
- `rescue/rules/graph/dryrun.py` — sample runs and the Save-time dry run.
- `rescue/rules/graph/fields.py` — per node type pop-up field descriptors and `read_settings`.
- `rescue/rules/adapters/binds.py` — bind registry and `inputs_by_binds`.
- `rescue/rules/editor_views.py` — editor view mixin actions (check, node form, link form, apply, connect, save, try). `views.py` keeps the list pages.
- `templates/rescue/rule_set_editor.html` (rewritten), `_graph_node_form.html`, `_graph_link_form.html`.
- `static/js/rule_graph_editor.js` (state, server calls, live check, problem list, unsaved guard), `rule_graph_canvas.js` (nodes, links, drag, wire, palette), `rule_graph_dialogs.js` (pop-ups, "Connect to…", keyboard); `static/css/rule_graph.css`.
- `rescue/tests/graph_builder.py` — `GraphBuilder` test helper (also used to generate the bundled JSON).
- `rescue/tests/fixtures/rule_parity.json` — parity fixtures from the schema-1 pipeline.
- `rescue/tests/test_rules_graph_*.py` (one per task below), `rescue/tests/test_rules_parity.py` (rewritten).
- `tests/browser/test_rescue_rule_graph.py`.
- `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`.

Modify: `rescue/rules/{models,service,library,rescore,preview,views}.py`, `rescue/rules/adapters/{common,line,maze,simulation}.py`, `rescue/rules/library/rcj-rule-sets.json` (regenerated), `rescue/judging_line.py`, `rescue/judging_simulation.py`, `templates/rescue/stage_rules.html`, `docs/ARCHITECTURE.md`, `docs/DESIGN.md`, `docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md` (header note).

Delete (Task 11 unless noted): `rescue/rules/{engine,schema,dryrun,editor,editor_page,formula}.py`, `templates/rescue/_rule_field.html`, `_rule_groups.html`, `static/js/rule_editor.js`, `static/css/rule_editor.css` (replaced in Task 15), `rescue/tests/test_rules_editor.py`, `test_rules_formula.py`, the schema-only tests in `test_rules_service.py` / `test_rules_review.py`, `tests/browser/test_rescue_rules_lists.py`; the rewritten parts of `tests/browser/test_rescue_rules.py` (Task 18).

## Task Dependencies and Parallel Lanes

| Task | Needs | Lane |
|---|---|---|
| 1 Format doc, model, catalogue | – | A |
| 2 Graph check | 1 | A |
| 3 Evaluator core | 1 | B (parallel with 2, 7, 12) |
| 4 List and factor nodes | 3 | B |
| 5 Sample runs and dry run | 2, 4 | A+B join |
| 6 Parity fixtures from schema 1 | – | C (**first**; must be committed before Task 7 touches the adapters, because the generator runs the old adapters and engine; parallel with 1–5) |
| 7 Adapters by binds | 1, 6 | D (parallel with 2, 3, 12) |
| 8 Bundled 2026 trio as graphs | 2, 4, 5, 7 | join |
| 9 Parity tests | 6, 8 | join |
| 10 Remaining bundled sets | 8, 6 | join |
| 11 Cutover: storage, service, library, judging, deletions | 5, 9, 10 | join; **no parallel work in `rescue/rules/` while it runs** |
| 12 Pop-up fields and settings reader | 1, 2 | E (parallel with 3–10) |
| 13 Editor view and page shell | 11, 12 | |
| 14 Client state, live check, problem list | 13 | |
| 15 Canvas, palette, wiring | 14 | |
| 16 Pop-ups, "Connect to…", keyboard | 15 | |
| 17 Docs | 16 | |
| 18 Browser tests and whole-branch verification | 16, 17 | |

Task 7 changes the adapters' output, so from Task 7 until Task 11 the old scoring tests (`test_rules_parity.py`, the scoring tests of `test_rules_service.py`, `test_judging*.py`) fail and only each task's own files are run; Task 11 makes the whole rescue suite green again (tests of removed behavior are deleted there). Between Task 11 and Task 13 the editor page is a read-only stub.

---

### Task 1: Format document, model and catalogue

**Files:**
- Create: `docs/superpowers/specs/2026-12-05-rescue-rule-graph-format.md`, `rescue/rules/graph/__init__.py` (empty), `model.py`, `units.py`, `catalogue.py`
- Test: `rescue/tests/test_rules_graph_catalogue.py`

**Interfaces:**
- Produces (`model.py`):
  `FORMAT = "rcj-rule-graph"`, `VERSION = 1`, `class GraphFormatError(ValueError)` (message is a plain sentence);
  `empty_graph(league: str, name: str) -> dict` (one `final` node, no links);
  `read(definition) -> dict` (returns it when it is a dict with `format == FORMAT`, `version <= VERSION`, `nodes` and `links` lists of dicts, else raises `GraphFormatError`);
  `is_graph(definition) -> bool`; `node(graph, node_id) -> dict | None`; `links_to(graph, node_id, port=None)`, `links_from(graph, node_id, port=None) -> list[dict]`; `canonical(graph) -> dict` (deep copy without any node `pos`, used by the content hash); `normalize_binds(graph) -> list[str]` (clears a `binds` whose bind name does not fit the node type or league, returns one sentence per cleared bind; uses `adapters.binds.BINDS`, wired in Task 7, so here it only clears binds on non-input nodes).
- Produces (`units.py`): `to_milli(text: str) -> int` and `from_milli(milli: int) -> str` (decimals with at most 3 places; `ValueError` otherwise), moved unchanged from `rescue/rules/editor.py:75-90`.
- Produces (`catalogue.py`): `LINK_TYPES: dict[str, LinkType]` (`points`, `count`, `yesno`, `factor`, `list`, `time`; `LinkType(label, color)`); `Port(id, dir, type, label, min, max)` dataclass (`dir` is `"in"|"out"`, `max is None` means unbounded); `NodeType(type, kind, label, group, blurb, color, defaults, ports)` with `kind` in `input|calc|final`; `NODE_TYPES: dict[str, NodeType]` for exactly the 6 input, 16 calculation and 1 final types of the spec; `ports_of(node: dict) -> list[Port]` (depends on settings: `sum/compare/condition` `carries`, `factorList` `less` min 1 when `lessMilli > 0` and `needed` min 1 when `deadAfterLive`); `port_of(node, port_id) -> Port | None`; `new_node(type: str, node_id: str, *, label: str = "", pos: dict | None = None) -> dict` (defaults filled; inputs get `binds: ""`); `can_connect(graph, from_node, from_port, to_node, to_port, *, ignore_link=None) -> tuple[bool, str]` (`reason` is a plain sentence: missing port, wrong direction, self, type mismatch, already wired, port full, would loop); `describe() -> dict` (JSON for the palette: types with label/kind/group/blurb/color, link types).

- [ ] **Step 1: Copy and amend the format doc.** Copy the spike's `graph-format.md` to the path above. Apply the spec's changes and these: no `screen` block; node `binds` (string, empty for a new input); no `factorList.arithmetic`; no `count.filledBy`; `{n, d}` exact values; list of bind names and their node types from Task 7; the Findings section of this plan (evacuation wiring, `line.lops_total`).
- [ ] **Step 2: Write the failing tests.**
  - `test_the_catalogue_has_exactly_the_spec_node_types` (set equality of `NODE_TYPES` with the 6 + 16 + `final` names of the spec).
  - `test_final_has_score_raw_time_ports_with_the_spec_cardinality` (`score` 1..1, `raw` 0..1, `time` 0..1, all `in`).
  - `test_ports_follow_the_settings_that_retype_them` (`sum` with `carries: "count"` has `count` ports; `factorList` `less` is `min 0` with `lessMilli: 0` and `min 1` with `lessMilli: 50`; `needed` follows `deadAfterLive`).
  - `test_can_connect_refuses_each_wrong_wiring_with_a_sentence` (wrong direction, type, self, duplicate, port at max, cycle; assert the reason text names the reason; an accepted wiring returns `(True, "")`).
  - `test_read_refuses_a_higher_version_and_keeps_unknown_settings` and `test_read_refuses_garbage` (`None`, `[]`, `{"format": "x"}`, `nodes` a string).
  - `test_canonical_drops_pos_only` and `test_to_milli_takes_three_decimals_and_refuses_four`.
- [ ] **Step 3: Run** `uv run pytest rescue/tests/test_rules_graph_catalogue.py -q`. Expected: FAIL (modules missing).
- [ ] **Step 4: Implement** the three modules. Port the node table, port lists and defaults from `graph-engine.js` (`N`/`def`), minus `screen`, `filledBy` and `arithmetic`; cardinality `INF` becomes `None`. Colors from the spike.
- [ ] **Step 5: Run** the test file; expected PASS. `ruff check rescue/rules/graph rescue/tests/test_rules_graph_catalogue.py`.
- [ ] **Step 6: Commit** `feat(rescue): rule graph format, catalogue and wiring rules`.

---

### Task 2: Graph check

**Files:** Create `rescue/rules/graph/check.py`; Test `rescue/tests/test_rules_graph_check.py`.

**Interfaces:**
- Consumes: Task 1 `read`, `ports_of`, `NODE_TYPES`, `LINK_TYPES`, `links_to/from`.
- Produces: `Problem(level, code, message, nodes, links, field)` dataclass (`level` `"error"|"note"`, `nodes`/`links` lists of ids, `field` a pop-up field key such as `port:score`, `table`, `value`, or `""`) with `as_json() -> dict`; `check(graph) -> list[Problem]` — total on arbitrary JSON (a `GraphFormatError` becomes one error with code `format`); `errors(problems) -> list[Problem]`.

Codes (one test each, asserting `code`, the `nodes`/`links` named and the `field`): errors `format`, `unknown-type`, `duplicate-id`, `final-count`, `link-end`, `port-missing`, `direction`, `type-mismatch`, `needs-input`, `too-many`, `cycle`, `dangling`, `field-missing`, `field-kind`, `table-empty`, `no-value` (floor/ceiling without a number), `capped-max`, `fraction-at-final` ("add a rounding node": a `multiply` node upstream of `final.score` with no `rounding` node between; same for `final.raw`, field `port:raw`); notes `unused-input`, `no-binds`, `bind-cleared` (carries the sentence from `normalize_binds`).

- [ ] **Step 1: Write the failing tests**, built with small graphs through `rescue/tests/graph_builder.py` (create it here, see Task 8 for its signature: `GraphBuilder(league, name)` with `.add(id, type, label="", **settings)`, `.link("a.port", "b.port", **settings)`, `.many([...], "b.port")`, `.graph`). Plus:
  - `test_a_valid_graph_has_no_problems` (a `tick` → `condition` → `final`-shaped small graph).
  - `test_the_check_never_raises_on_garbage` (parametrized: `None`, `5`, `[]`, nodes with missing keys, links pointing at ids that do not exist, `settings: None`, a 5,000-node random graph returns in under a second).
  - `test_every_problem_names_node_link_and_field` (the `type-mismatch` case names both nodes, the link and `port:<in port>`).
  - `test_an_input_nothing_scores_is_a_note_not_an_error` and `test_an_input_without_binds_is_a_note`.
  - `test_a_fraction_reaching_final_without_rounding_is_refused_and_a_rounding_node_fixes_it`.
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_check.py -q`; expected FAIL.
- [ ] **Step 3: Implement `check(graph: object) -> list[Problem]`** by porting `check` from `graph-engine.js` (cycle by DFS, dangling by reverse reachability from `final`, list-field settings via the upstream `list` node), adding the new codes. The setting-vs-field table (`table`, `rowCount`, `factorList`) is the spike's `need` list. Messages are plain sentences naming nodes by label (`DESIGN.md` writing style).
- [ ] **Step 4: Run** the file; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): graph check with one problem per failure`.

---

### Task 3: Evaluator core

**Files:** Create `rescue/rules/graph/evaluate.py`, `nodes.py` (core node functions); Test `rescue/tests/test_rules_graph_evaluate.py`.

**Interfaces:**
- Consumes: Task 1 catalogue (`ports_of`, `NODE_TYPES`).
- Produces (`evaluate.py`): `Result(score: int, raw_score: int, time_seconds: int | None, breakdown: list[dict])` dataclass; `class NodeError(Exception)` with `.node_id`; `evaluate(graph: dict, run: dict[str, object]) -> Result` (`run` maps input node id to its value; a missing id is the unbound default); `to_json(value) -> int | dict` (`Fraction` → int when whole else `{"n", "d"}`; `bool` stays); `from_json(value) -> Fraction | int`.
- Breakdown entry: `{"node": id, "label": str, "kind": "points"|"count"|"factor", "value": int | {"n","d"}}`, in evaluation order, for each calculation node's first output port whose value is not neutral (points ≠ 0, count ≠ 0, factor ≠ 1); `yesno` ports are left out. Always JSON-safe.
- Run value shapes: `tick` bool; `tickMap` `[{"done": bool, "n": int}]`; `count`/`capped`/`time` number; `list` `[{field key: value}]`.

Semantics to pin (each has a test): topological order from the wiring; a link `cap` (integer, only `points`/`count` links) applied as `min(value, cap)` before the target sees it; unbound inputs: tick no, count/capped 0, list no rows, time `None`; `count` clamps to `[min (default 0), max]`; `capped` to `[0, max]`; `time` to `[0, limit]` (`None` stays `None`; so `final.time` unwired or unbound is `None`); `fixed`, `pointsPer` (points × count), `deduction` (−`pointsOff` × count), `bonus` (constant + Σ terms), `sum`, `compare` (`gt|gte|lt`), `condition` (`all|any` of the yes/no inputs; `otherwise` default 0, 1 for factor), `floor`, `ceiling`, `rounding` (`floor(x + 1/2)`), `factorConst` (`Fraction(milli, 1000)`), `multiply` (points × each factor in link order; no factors leaves points unchanged). `final`: score = whole `Fraction` → int, otherwise `floor(x + 1/2)` as a backstop (the check refuses such graphs); raw defaults to score; time as above.

- [ ] **Step 1: Write the failing tests** (graphs from `GraphBuilder`):
  - `test_rounding_is_half_up_toward_plus_infinity` (−5/2 → −2, 5/2 → 3, −7/2 → −3).
  - `test_two_chained_factors_stay_exact` (100 points × 1.1 × 1.05 = 231/2 → rounds to 116; breakdown holds `{"n": 231, "d": 2}` for the multiply node and `json.dumps` works).
  - `test_a_link_cap_limits_the_value_on_the_way` (count 9 through a `cap: 3` link into `pointsPer` 10 → 30).
  - `test_unbound_inputs_score_with_the_defaults_and_never_raise` (empty run on a graph with one of each input type: score 0, time `None`).
  - `test_condition_all_and_any_and_otherwise` and `test_compare_gt_gte_lt`.
  - `test_floor_and_ceiling_apply_in_wiring_order` (deduction after rounding, then floor 0, then ceiling 100).
  - `test_final_time_is_clamped_to_the_limit_and_unwired_time_is_none`.
  - `test_the_breakdown_lists_only_non_neutral_nodes_in_order`.
  - `test_a_node_that_fails_names_itself` (a `floor` with `value: None` raises `NodeError` with that id).
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_evaluate.py -q`; expected FAIL.
- [ ] **Step 3: Implement** with Kahn ordering over `links`; per-node functions in `nodes.py` keyed by node type, each `fn(settings, ins: dict[str, list], run_value) -> dict[str, value]`; port the spike's `evalFn`s with `Fraction` in place of `frac/addV/mulV`. Caps and `NodeError` wrapping in `evaluate`.
- [ ] **Step 4: Run** the file; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): exact graph evaluator, core nodes`.

---

### Task 4: List and factor nodes

**Files:** Modify `rescue/rules/graph/nodes.py`; Test `rescue/tests/test_rules_graph_nodes.py`.

**Interfaces:**
- Consumes: Task 3 `nodes.py` registry and `evaluate`.
- Produces: node functions for `table` (outputs `points` and `units`), `rowCount`, `factorList`, `factorCount`; `MAX_EXPONENT = 1000` in `nodes.py`.

Semantics (port `tableEval`, `rowCount` and `factorListEval` from the spike, exact `Fraction`, no `arithmetic`): `table.lookup` `category|attempt|quantity|perTile` with `rowsWhere`; a missing category scores 0; `attempt` skips values ≤ 0 and uses the last row for later attempts; `quantity` caps by `capField` then `totalCap` in row order, and a missing key takes the largest key at or below the quantity; `perTile` is `max(tiles, 0) × table[clamp(attempts, 0, len − 1)]`; `rowCount` modes `ticked|first|sum`; `factorList` counts one factor per entry in the right zone (`rightZone`), a dead entry only after `needed` live ones counted (`deadAfterLive`), factor `max(factorMilli − lessMilli × less, floorMilli)` thousandths, no counted entry gives ×1; `factorCount` is `Fraction(factorMilli, 1000) ** min(max(count, 0), MAX_EXPONENT)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_factor_count_matches_hand_computed_values` (1100 milli: count 0 → 1, 1 → 11/10, 3 → 1331/1000, 2 with 1050 milli → 441/400; exact `Fraction`, not float).
  - `test_a_factor_from_a_huge_count_returns_at_once` (count `10**18` finishes under 0.5 s and equals the value for 1000).
  - `test_evacuation_multiplier_examples_from_the_2026_rules`: 1 live in green → 1.4; two live → 1.4² ; three live in green with 2 evacuation lack of progress → 1.3³; many entries with 4+ lack of progress → floor 1.25 per entry; a live victim in the wrong zone → ×1; dead in red counts only after all live counted (`needed` = live victims on the map); dead before the live ones are counted → ×1.
  - `test_table_per_tile_by_attempt`, `test_table_by_category_missing_category_is_zero`, `test_table_quantity_caps_per_row_then_in_total`, `test_row_count_modes`.
  - `test_a_list_row_missing_a_field_scores_with_zero_not_an_error`.
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_nodes.py -q`; expected FAIL.
- [ ] **Step 3: Implement** in `nodes.py` (keep the file under 1,000 lines; split `lists.py` if it grows).
- [ ] **Step 4: Run** the file plus `test_rules_graph_evaluate.py`; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): table, row count and factor nodes in the graph evaluator`.

---

### Task 5: Sample runs and dry run

**Files:** Create `rescue/rules/graph/dryrun.py`; Test `rescue/tests/test_rules_graph_dryrun.py`.

**Interfaces:**
- Consumes: Task 2 `Problem`, Task 3 `evaluate`/`NodeError`, Task 4 nodes.
- Produces: `sample_runs(graph) -> list[dict]` (built from the input nodes alone, no adapter: one run where every input is filled — tick yes, count/capped at its max or 3, `tickMap` rows done with `n` 1 and 2, `list` rows with every combination of its choice fields (at most 12) and number fields 0 and 2, time 1 — one run where nothing is recorded, one mixed run); `problems(graph) -> list[Problem]` (error code `dry-run` naming the failing node, `nodes=[id]`, empty list when all runs score).

- [ ] **Step 1: Write the failing tests:** `test_a_graph_that_scores_has_no_dry_run_problem`; `test_the_dry_run_names_the_node_the_engine_fails_on` (a `table` whose keys are not numbers: problem has that node id); `test_sample_runs_cover_every_choice_of_a_list_field`; `test_the_dry_run_passes_the_unfilled_run` (an empty run never fails).
- [ ] **Step 2: Run** the file; expected FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): dry run of a graph on sample runs`.

---

### Task 6: Parity fixtures from the schema-1 pipeline (start first; before Task 7)

Generated once from the current code (`41201e729` + design commits), then committed. Once Task 7 changes the adapters and Task 11 deletes the engine this cannot be regenerated; that is the point.

**Files:** Create `rescue/tests/fixtures/rule_parity.json`; Test `rescue/tests/test_rules_graph_fixtures.py` (shape only here; the comparison is Task 9). The generator script is throwaway: write it outside the repo (`C:/Users/stefa/Documents/RoboCup/project-map/rules-visual-prototype/parity/make_fixtures.py`), do not commit it.

**Interfaces:** Produces the JSON `{"generated_from": "<sha>", "sets": {<bundled rule set name>: {"entry": bool, "maps": [map definition, …], "runs": [{"map": index, "payload": {...}, "expected": {"score": int, "raw": int, "time": int|null} | "refused"}]}}}`. Sets: Rescue Line 2026, Rescue Line Entry 2026 (entry payloads), Rescue Maze 2026 (each ≥ 300 runs on about 12 maps, Line evacuation index `0..checkpoints + 1`), Rescue Simulation 2026 (≥ 300 `{score, minutes, seconds}` including −1001, −1000, 0, 100000 and minutes past the limit; `map` null). Size budget: under 1.5 MB per set (shrink the maps, not the runs).

- [ ] **Step 1: Write the failing test** `test_the_parity_fixture_file_has_enough_runs_per_rule_set` (every set above present, `len(runs) >= 300`, every run has `expected`, at least 80 % of Line/Maze runs are not `"refused"`, the file holds `generated_from`).
- [ ] **Step 2: Run** it; expected FAIL (file missing).
- [ ] **Step 3: Generate.** The script imports the generators `_line_map`, `_line_payload`, `_maze_map`, `_maze_payload` from `rescue/tests/test_rules_parity.py` (seeded; maps from seeds 0..11, payloads from `random.Random(seed)`), runs each through the old pipeline exactly as `_both` does (`adapter.observe(run_map, payload, definition)` → `evaluate(definition, observations)`, `InvalidJudgeLog` → `"refused"`), with the definitions from the bundled JSON. Record `git rev-parse HEAD`.
- [ ] **Step 4: Run** the test; expected PASS. Check the file sizes.
- [ ] **Step 5: Commit** `test(rescue): parity fixtures generated from the schema-1 engine`.

---

### Task 7: Adapters keyed by binds

**Files:** Create `rescue/rules/adapters/binds.py`; Modify `rescue/rules/adapters/{common,line,maze,simulation}.py`, `rescue/rules/graph/model.py` (`normalize_binds`); Test `rescue/tests/test_rules_graph_adapters.py`.

**Interfaces:**
- Consumes: Task 1 `model`, catalogue.
- Produces: `BINDS: dict[str, dict[str, str]]` league → bind name → required node type:
  Line: `line.items.gap|speedbump|intersection|ramp|obstacle|seesaw` (`tickMap`), `line.stretches` (`list` rows `{tiles, reached, lop}`), `line.last_stretch` (`list` rows `{tiles, lop}`), `line.lops_evac`, `line.lops_total`, `line.live_victims` (`count`), `line.victims` (`list` rows `{kind, zone}` in the order rescued, `kind` live|dead, `zone` green|red), `line.exit`, `line.showed_up` (`tick`).
  Maze: `maze.items.checkpoint|speedbump|ramp|steps` (`tickMap`), `maze.blue` (`list` rows `{visits}`), `maze.victims` (`list` rows `{type, allowed, scored, tile, kits}`), `maze.lops`, `maze.misidentifications` (`count`), `maze.exit` (`tick`).
  Simulation: `sim.score` (`count`), `sim.time` (`time`).
  `inputs_by_binds(graph, values: dict[str, object]) -> dict[str, object]` (node id → value for each input node whose `binds` is in `values`; a node without binds or with another league's bind gets no entry).
  Adapters: `line.observe(run_map, payload, graph, *, entry=False) -> (run: dict, log: dict)`, `maze.observe(...)`, `simulation.observe(run_map, payload, graph)`; the `log` keys stay exactly today's (`LoPs`, `tiles`, `rescueOrder`, `exitBonus`, `showedUp`, …, simulation `manual_entry`, `score`, `minutes`, `seconds`). `entry` (Line Entry, from the league) makes consecutive ramp tiles one ramp. `simulation.limits(graph) -> {"min_score": int|None, "max_score": int|None, "max_time_seconds": int|None}` from the nodes bound to `sim.score` and `sim.time`. `line.build_line_path_tiles`, `checkpoint_count`, `maze.ordered_scoring_tiles` stay (judge views use them). The payload cleaning and `InvalidJudgeLog` messages stay as they are.
  `normalize_binds(graph)` now clears a bind that is not in `BINDS` for the graph's league or whose required node type differs from the node type, returning the sentences.

Line values: `line.items.<kind>` rows `{"done": bool, "n": count on the tile}` (the old `Instance.attrs["count"]`); `line.stretches` one row per checkpoint (`tiles`, `reached`, `lop` = `lops[section]`); `line.last_stretch` one row (`tiles`, `lop`); `line.lops_evac` = `lops[EvacuationAreaLoPIndex]`; `line.lops_total` = sum of the cleaned `lops` list; `line.live_victims` = the map's live victims.

- [ ] **Step 1: Write the failing tests:**
  - `test_line_inputs_follow_the_binds_of_the_graph` (a two-checkpoint map from `rescue/tests/test_judging_line.py::_map_with_two_checkpoints`; asserts rows for stretches, last stretch, evac slot, total, victims in order, ticked items).
  - `test_the_evacuation_slot_is_in_its_stretch_row_and_in_the_evac_input_and_counted_once_in_the_total`.
  - `test_unbound_and_foreign_binds_get_no_value` and `test_a_bind_on_the_wrong_node_type_is_cleared_with_a_sentence` (`line.exit` on a `count`).
  - `test_a_line_entry_run_collapses_ramp_tiles_into_one_ramp`.
  - `test_junk_payloads_still_clean_to_whole_numbers` (negative, `"x"`, `None`, `10**18`, `2.7` lack of progress; no exception; values are `int ≥ 0`).
  - `test_maze_victim_rows_carry_allowed_kits_and_tile_type`, `test_simulation_limits_come_from_the_bound_nodes`.
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_adapters.py -q`; expected FAIL.
- [ ] **Step 3: Implement.** Keep each adapter's cleaning code; replace only the `Observations`/`Instance` construction by a plain dict of bind → value. The `engine.Instance`/`Observations` imports leave the adapters here; the old tests that depend on them fail until Tasks 9 and 11 (see the dependency note); run only this task's file now. Task 6 must already be committed.
- [ ] **Step 4: Run** the file; expected PASS. `ruff check rescue/rules`.
- [ ] **Step 5: Commit** `feat(rescue): adapters hand the engine inputs by binds`.

---

### Task 8: The 2026 trio as graphs

**Files:** Create `rescue/tests/graph_builder.py` (finish it); Modify `rescue/rules/library/rcj-rule-sets.json` (replace the three 2026 `definition` values; every other entry keeps its schema-1 definition until Task 10); Test `rescue/tests/test_rules_graph_library.py`.

**Interfaces:**
- Produces: `GraphBuilder(league: str, name: str)` with `.add(id, type, label="", *, binds="", pos=None, **settings) -> str` (fills catalogue defaults, `settings` override), `.link(src: "node.port", dst: "node.port", **link_settings) -> str` (type from the source port, ids `l1…`), `.many(sources, dst)`, `.graph -> dict`, `.layout()` (layered auto layout: x by longest-path depth × 280, y by order within the layer × 110, deterministic).
- Produces: the three bundled graphs. The throwaway generator (outside the repo, next to Task 6's) builds them with `GraphBuilder` and writes the JSON with `separators=(",", ":")` per node line.

Wiring, ported from `graph-data.js` `line()` / `maze()` and the bundled definitions, with these changes: exact arithmetic (no `arithmetic`); the Line graph has the `rounding` node before Final; no time input on Line and Maze; Line: `in_evac_lop` (`count`, bind `line.lops_evac`) feeds only the `factorList` `less` port; the −5 per lack of progress reads `in_lops_total` (`count`, bind `line.lops_total`) and the `rowCount`/`sum_lop` nodes are gone; `in_live` is a `count` bound to `line.live_victims`; the stretch lists keep `lop` for the per-tile tables. Take every point value, table and factor from the schema-1 definition in the same JSON file (`times_map_count` → one row per counted item), not from the spike. Simulation: `count` (min −1000, bind `sim.score`) → `final.score`; `time` (limit 600, bind `sim.time`) → `final.time`. Every input node has its `binds`; `final.raw` of Line is the sum before the multiplier.

- [ ] **Step 1: Write the failing tests** (parametrized over the three names, graphs read from the bundled JSON): `test_a_bundled_graph_has_no_check_problem_and_no_note` (`check` returns `[]`); `test_a_bundled_graph_passes_the_dry_run`; `test_every_input_is_bound_and_every_bind_fits_its_node_type`; `test_the_line_graph_has_one_rounding_node_before_final_and_the_evacuation_input_feeds_only_the_factor_list`.
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_library.py -q`; expected FAIL.
- [ ] **Step 3: Write `GraphBuilder`, run the generator, replace the three JSON values** (leave the file's `version`, names, `kind`, `year`, `variant`, `notes` untouched).
- [ ] **Step 4: Run** the file; expected PASS. Spot-check one score by hand: Line map with 2 checkpoints, both reached, no lack of progress, exit, one live victim in the green zone: `(tile points + exit bonus 60 + showed up 5) × 1.4` rounded half up.
- [ ] **Step 5: Commit** `feat(rescue): Line, Maze and Simulation 2026 as rule graphs`.

---

### Task 9: Parity tests

**Files:** Modify `rescue/tests/test_rules_parity.py`; Create `rescue/tests/test_rules_graph_parity.py` (fixtures and hand-computed examples); Modify `rescue/tests/test_rules_graph_fixtures.py` (add the comparison).

**Interfaces:**
- Consumes: Task 6 fixtures, Task 7 adapters, Task 8 graphs, Task 3 `evaluate`.
- Produces: helper `score_with_graph(adapter, run_map, payload, graph) -> tuple | type[InvalidJudgeLog]` in the test module (adapter → run inputs → `evaluate` → `(score, raw, time)`).

- [ ] **Step 1: Write the failing tests:**
  - `test_graphs_score_like_the_schema_1_engine_on_the_fixtures` (parametrized over every set in the fixture file; compares score, raw and time, and `"refused"` ⇄ `InvalidJudgeLog`; every mismatch must be in `LINE_FLOAT_BOUNDARY`).
  - `test_the_only_differences_are_float_boundary_cases` (the exceptions table `{(set name, run index): (legacy score, graph score)}`; asserts the set of mismatches equals the table exactly and each differs by 1 point; a comment per entry gives the exact value, e.g. `87.5` that the old float product landed on `87.49999…`).
  - Hand-computed Line examples from the 2026 rules: multipliers 1.4 / 1.35 / 1.3 / 1.25 for 1, 2, 3, 4+ evacuation lack of progress with the 1.25 floor; dead only after all live; exit bonus 60 − 5 per lack of progress floored at 0 and only with the exit; `showed up` +5 only when showed up or scoring; a half rounds up.
  - Maze examples: victim 5/15/10/30 by type and tile type, kits 10/30 with 8 in total and the per-victim allowed cap, blue tile 30/20/10 by visit and 10 for the first visit, exit bonus only with the exit, misidentification −5, never below 0.
  - `test_the_graph_pipeline_matches_the_oracle_on_3000_random_maps` — the existing oracle tests (`test_line_matches_legacy`, `test_maze_matches_legacy`, `test_simulation_matches_legacy`, `test_hand_built_maps_match_legacy`, `test_import_cms_maps_match_legacy`) repointed at `score_with_graph` with the bundled graphs; float-boundary seeds are listed by seed in the same exception table and the same 1-point assertion applies.
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_parity.py rescue/tests/test_rules_graph_fixtures.py rescue/tests/test_rules_parity.py -q`; expected FAIL on mismatches (the first run lists them).
- [ ] **Step 3: Triage.** For every mismatch confirm the difference is exactly 1 and the exact value (computed with `Fraction`) is a half-integer, then add it to the table with its explanation. Any other mismatch is a bug in Tasks 3, 4, 7 or 8: fix it there, not in the test.
- [ ] **Step 4: Run** the three files; expected PASS.
- [ ] **Step 5: Commit** `test(rescue): graph parity with the schema-1 engine and the legacy oracle`.

---

### Task 10: The remaining bundled sets

**Files:** Modify `rescue/rules/library/rcj-rule-sets.json`; Test `rescue/tests/test_rules_graph_library.py`, `test_rules_graph_parity.py`.

**Interfaces:** Produces graphs for Rescue Line Entry 2026 (the 2026 Line graph; its one ramp per run comes from the league), and the three Technical Challenge 2026 sets (`kind` `technical_challenge`). Technical Challenge inputs have no adapter, so `binds` is empty and the check gives `no-binds` notes (allowed there). Their `choice` elements become a `list` input with one choice field and a `table` by category; counts become `count`/`capped` → `pointsPer`; counters become `deduction`; bonuses/floors as in the schema-1 definition; time limits on a `time` node.

- [ ] **Step 1: Extend the tests:** parametrize the Task 8 check and dry-run tests over all seven names (notes allowed only for the Technical Challenge sets: assert the notes are all `no-binds`); add Entry to the fixture comparison (already in the fixtures); add one hand-computed example per Technical Challenge set from its schema-1 definition (e.g. Line TC: 3 intersections × 10 + 80 per red turn, exit 45 − 5 per positioning error).
- [ ] **Step 2: Run** the two files; expected FAIL.
- [ ] **Step 3: Generate and replace** the remaining definitions with the throwaway generator.
- [ ] **Step 4: Run** the two files; expected PASS (`library.load_bundled` is not touched yet).
- [ ] **Step 5: Commit** `feat(rescue): the other bundled rule sets as graphs`.

---

### Task 11: Cutover — storage, service, library, rescore, preview, judging, deletions

One atomic task: after it nothing imports the schema-1 engine.

**Files:**
- Modify: `rescue/rules/models.py`, `service.py`, `library.py`, `rescore.py`, `preview.py`, `views.py` (list pages, rules card, stub editor), `map_items.py` (keep `LINE`, `MAZE`, `BY_LEAGUE`, `default_types`; delete the schema-1 helpers), `rescue/judging_line.py`, `rescue/judging_simulation.py`, `templates/rescue/stage_rules.html`, `core/setup/copy_tournament.py` (only if a test shows it needs it).
- Delete: `rescue/rules/{engine,schema,dryrun,editor,editor_page,formula}.py`, `templates/rescue/_rule_field.html`, `_rule_groups.html`, `static/js/rule_editor.js`, `rescue/tests/test_rules_editor.py`, `test_rules_formula.py`, the schema-only tests of `test_rules_service.py` (`test_the_bundled_rule_sets_are_valid`, `test_validate_*`, the `children`, `by_visit`, `lowest score`, `deduction floor`, `multiplier exact` and the four map-item tests at its end) and of `test_rules_review.py` (everything that builds a schema-1 definition or calls `editor`), `tests/browser/test_rescue_rules_lists.py`.
- Test: `rescue/tests/test_rules_service.py`, `test_rules_review.py` (the scoring, library, versions, rescore, copy, defaults, page tests, converted to graphs), `test_rules_graph_storage.py` (new).

**Interfaces:**
- Consumes: Tasks 2, 3, 5, 7, 8, 10.
- Produces: `models.content_hash(definition) -> str` hashing `graph.model.canonical(definition)` when `is_graph`, else the definition as is; `service.compute(run, payload, graph) -> dict` (same fields as today: `score`, `raw_score`, `judge_log` with `breakdown` and `earned`, `time_seconds` when set); `service.rule_set_for(stage)` raises `NoRuleSet` when the stored definition is not a readable graph; `library.load_bundled(only="")` validates each entry with `check` (errors → `ValueError(f"{name}: {message}")`) and `dryrun.problems`; `library.COPY_FIELDS` unchanged; `preview.try_it(rule_set, graph, run_pk)` reading the new breakdown by `node` (`_shown`: factor `× 1.4`, exact fractions shown to 3 decimals); `preview.map_counts(rule_set, graph)` keyed by input node id from the adapter's run inputs (`len(rows)`); `views.rules_card(...)["inputs"]` replaces `["elements"]`; the Rules page lists the input nodes (label, kind) in its "Judge inputs" card. `judging_line._entry_rules` uses `line.entry_rules(graph)`; `judging_simulation._context` reads `simulation.limits(graph)`; a stage whose rule set is unreadable renders as "no rules".
  Editor stub: the edit URLs still resolve (`rescue:rule_set_edit`, `rescue_rules:library_edit`); `rule_set_editor.html` is rewritten as a read-only list of nodes; POST is not offered. Task 13 replaces it.

- [ ] **Step 1: Write the failing tests** (`test_rules_graph_storage.py` unless noted):
  - `test_moving_a_node_makes_no_new_version` (`current_version()` twice around a `pos` change returns the same row; `rescore.stale_counts` is empty) — Review Focus 4.
  - `test_a_rule_set_in_the_old_format_never_500s` (rule set with `{"schema": 1, ...}` as stage rules: judge page for Line, Maze and Simulation say "no scoring rules yet", the Rules page and the stub editor load with 200 and a notice) — Review Focus 1.
  - `test_scoring_stores_the_version_and_the_breakdown_and_editing_keeps_old_runs_on_theirs` (the existing test, on graphs; breakdown entries have `node`, `kind`, `value`, JSON-safe).
  - `test_the_judge_log_breakdown_holds_exact_fractions_as_n_and_d` (a Line run with a 1.35 multiplier).
  - Converted existing tests: default rules for a new stage, shared copies, update from library, `load_bundled` idempotent and never touching copies, rescore listing, signed run not re-scored, **"Score corrected by hand: kept"**, tournament copy carrying edited graphs and leaving no second default, delete refused when used, library default never "first row", Rules card and templates tabs, `try_it` stores nothing.
- [ ] **Step 2: Run** the changed files; expected FAIL.
- [ ] **Step 3: Cut over** in this order: models hash; service/library/rescore/preview; judging readers; views list pages, rules card, stub editor, template; delete the files above and their imports (`rescue/rules/views.py` no longer imports `editor`, `editor_page`, `schema`); `grep -rn "rules.engine\|rules.schema\|rules.editor\|rules.formula\|rules.dryrun" .` returns nothing.
- [ ] **Step 4: Run** `uv run pytest rescue/tests -k "rules or judging or simulation_stage or run_page or run_writes" -q`, `uv run pytest tests/test_urls.py core/tests/test_archive_lock.py core/tests/test_no_db_only.py -q`, `ruff check`, `ruff format --check`, `uv run python manage.py makemigrations --check --dry-run`, `uv run python scripts/check_file_size.py`; expected all PASS / clean.
- [ ] **Step 5: Commit** `refactor(rescue)!: score with rule graphs, remove the schema-1 engine and form editor`.

---

### Task 12: Pop-up field descriptors and settings reader

**Files:** Create `rescue/rules/graph/fields.py`; Test `rescue/tests/test_rules_graph_fields.py`.

**Interfaces:**
- Consumes: Task 1 catalogue and `units`, Task 2 `Problem`.
- Produces: `Field(key, label, kind, choices=(), help="", shows=None)` dataclass (`kind`: `text|int|milli|tick|select|rows`; `shows` = `{other field key: [values]}` for fields that appear only for some choices, e.g. `table.lookup`; `rows` carries `columns` for table rows and list fields); `fields_for(node: dict, graph: dict) -> list[Field]` (name first; per type exactly the settings of the format doc, choices for `mapItem` from `map_items.BY_LEAGUE[graph["league"]]`, field-name pick lists from the upstream `list` node; no `binds`, no judge-screen field); `link_fields(link, graph) -> list[Field]` (name, `cap` for `points`/`count` links); `read_settings(node_or_link: dict, graph: dict, values: dict) -> tuple[dict, dict[str, str]]` (the new `label` and `settings` merged over the old ones so unknown keys survive; the second value maps field key → sentence for each refused entry: more than 3 decimals, not a whole number, empty required number, duplicate table key, `by` naming a missing field).

- [ ] **Step 1: Write the failing tests:** `test_a_factor_typed_as_1_35_is_stored_as_1350_milli_and_four_decimals_are_refused_at_its_field`; `test_unknown_settings_keys_survive_an_edit`; `test_a_table_lookup_only_shows_the_fields_of_its_kind` (`shows`); `test_a_floor_needs_a_whole_number`; `test_a_duplicate_table_key_is_refused_at_the_table`; `test_no_field_edits_binds_and_no_node_has_a_screen_field`; `test_link_cap_must_be_a_positive_whole_number_and_only_on_points_and_count_links`.
- [ ] **Step 2: Run** the file; expected FAIL.
- [ ] **Step 3: Implement.** Reuse the settings list of the format doc; keep one descriptor table keyed by node type.
- [ ] **Step 4: Run** the file; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): rule graph pop-up fields and settings reader`.

---

### Task 13: Editor view and page shell

**Files:** Create `rescue/rules/editor_views.py`, `templates/rescue/_graph_node_form.html`, `_graph_link_form.html`; Modify `rescue/rules/views.py` (list pages use the new mixin; New card makes `empty_graph`), `templates/rescue/rule_set_editor.html` (page shell: header facts, "Not saved" summary, form with hidden `graph`, palette / canvas / problem list placeholders the JS fills, Try card, save bar); Test `rescue/tests/test_rules_graph_editor.py`.

**Interfaces:**
- Consumes: Tasks 1, 2, 5, 11, 12.
- Produces on `EditorMixin` (used by `RuleSetEditView` and `LibraryEditView`; permissions, locked-post and URLs unchanged, **no new URL names**): `GET` renders the page with `graph_json`, `palette` (`catalogue.describe()`), `problems` (`check` + `dryrun`), `changes` (sentence list: nodes/links added, removed, renamed, settings changed; `pos` changes are not changes), `used_by`, `copies`, `can_try`. `POST` actions, all CSRF-protected, decided by `action`:
  - `check` → JSON `{"problems": [Problem.as_json()…], "ports": {node id: [Port as dict…]}, "cleared": [sentences]}` (never stores).
  - `node_form` (`graph`, `node` id or `new_type`) and `link_form` (`graph`, `link`) → HTML fragments of the pop-up with each problem under its field and, for node forms, the "Connect to…" and "Connections" parts built with `can_connect`.
  - `apply` (`graph`, `node|link`, typed `values`) → JSON `{"ok": true, "item": {...}}` or `{"ok": false, "errors": {field: sentence}}` through `fields.read_settings`.
  - `connect` (`graph`, endpoints) → JSON `{"ok", "reason"}` from `can_connect`.
  - `save` → `normalize_binds`, `check` errors or dry-run errors refuse with status 400 and the "Not saved" summary (links to the node, each line naming node/link/field); otherwise stores, `messages.success("Saved. Runs already scored keep the rules they were scored with.")`, redirect; `graph == stored` → `messages.info("Nothing to save: there are no changes.")`.
  - `try` → the existing "Try these changes" card behavior (draft kept in the hidden field).
  A garbled posted `graph` (not JSON, wrong shape) answers 400 with one sentence and stores nothing — Review Focus 3. A library-original editor has no Try card (as today).

- [ ] **Step 1: Write the failing tests:** `test_save_stores_a_valid_graph_and_refuses_an_invalid_one_with_the_problem_named`; `test_a_garbled_graph_is_a_400_with_a_sentence_and_nothing_is_stored` (parametrized: `""`, `"{"`, `"[]"`, `{"format": "rcj-rule-graph", "version": 9}`, nodes as a string, 5,000 noise nodes) — Review Focus 3; `test_check_returns_problems_ports_and_cleared_binds_and_stores_nothing`; `test_node_form_shows_a_problem_under_its_field_and_lists_connect_targets`; `test_apply_refuses_four_decimals_at_the_field`; `test_connect_refuses_a_loop_with_the_reason`; `test_saving_a_save_after_only_moving_nodes_says_nothing_to_save`; `test_only_staff_who_configure_the_league_may_edit` and `test_a_copy_of_another_leagues_rules_cannot_be_opened_from_this_stage` (converted from the old editor tests); `test_try_it_scores_a_run_under_the_draft_and_stores_nothing`; `test_the_editor_trail_runs_through_the_stage_and_its_rules_page`; `test_a_rule_set_in_the_old_format_opens_an_empty_graph_with_a_notice` (continues Task 11).
- [ ] **Step 2: Run** `uv run pytest rescue/tests/test_rules_graph_editor.py -q`; expected FAIL.
- [ ] **Step 3: Implement** the mixin and templates (cards, alerts, buttons per `docs/DESIGN.md`; fragments use plain `<form data-graph-form>` with `data-field` attributes and `data-show-field`/`data-show-values` for `shows`).
- [ ] **Step 4: Run** the file and `uv run pytest tests/test_urls.py core/tests/test_archive_lock.py -q`; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): graph editor actions and page`.

---

### Task 14: Client state, live check and problem list

**Files:** Create `static/js/rule_graph_editor.js`, `static/css/rule_graph.css`; Modify `templates/rescue/rule_set_editor.html` (script tags, `data-` hooks); Delete `static/css/rule_editor.css`.

**Interfaces:**
- Produces (`rule_graph_editor.js`, an IIFE exposing `window.RuleGraph`): `RuleGraph.state = {graph, selection: {kind: "node"|"link"|null, id}, problems, ports}`; `RuleGraph.update(mutator)` (applies a change to `state.graph`, writes the hidden `graph` field, marks unsaved, schedules a debounced `check` POST of 200 ms); `RuleGraph.on(event, fn)` for `change`, `problems`, `select`; `RuleGraph.post(action, data) -> Promise<json|html>`; `RuleGraph.newId(prefix) -> string` (never reuses an id of a deleted node); the problem list (`<ul aria-label="Problems">`, errors then notes, each a button naming the node that selects and focuses it and opens its pop-up on Enter); an `aria-live="polite"` line announcing "N problems" / "No problems"; the unsaved-changes `beforeunload` guard (from `rule_editor.js`); `submit` clears the guard.

- [ ] **Step 1: Write the browser test first** (`tests/browser/test_rescue_rule_graph.py::test_the_problem_list_follows_the_draft`): open a stage's editor, assert the problem list shows the unwired `Final score` line, nothing is stored, and a note line for an input with no binds when one is added by the test through `RuleGraph.update` (page `evaluate`).
- [ ] **Step 2: Run** it with the temporary LF copy of `scripts/browser-tests.sh` (`-k problem_list`); expected FAIL.
- [ ] **Step 3: Implement** the module and styles.
- [ ] **Step 4: Run** the browser test; expected PASS. Remove leftover containers.
- [ ] **Step 5: Commit** `feat(rescue): graph editor state, live check and problem list`.

---

### Task 15: Canvas, palette and wiring

**Files:** Create `static/js/rule_graph_canvas.js`; Modify `static/css/rule_graph.css`, template.

**Interfaces:**
- Consumes: `window.RuleGraph` (Task 14).
- Produces: nodes as focusable HTML elements (`role="group"`, `tabindex="0"`, `aria-label` = label + type + problem count) over an SVG layer of links (each link a focusable `role="button"` path with `aria-label="Link from A to B"`); each port a button showing `min..max` cardinality; palette of buttons grouped by `describe()` group (Enter or click adds a node at a free spot with a fresh id and selects it); mouse-only drag of nodes (updates `pos` only; shown without a "changed" mark); drag from an output port to an input port posts `connect` and adds the link only on `ok`, otherwise shows the reason beside the canvas (live region); Delete on a selected node or link removes it and its links; targets that cannot take the dragged type are dimmed using the ports of the last `check` response (type and direction only; the server decides the rest); auto layout for nodes without `pos` (layered, as `GraphBuilder.layout`).

- [ ] **Step 1: Write the failing browser tests:** `test_a_node_is_added_from_the_palette_with_the_keyboard` (Tab to the palette, Enter on "Rounding", a node appears, is selected and the problem list changes); `test_dragging_from_an_output_to_an_input_wires_two_nodes` (mouse down/move/up on port bounding boxes; the link exists in the hidden `graph` field); `test_a_refused_wire_says_why_and_adds_no_link` (a type mismatch shows the sentence from the server); `test_moving_a_node_only_changes_its_position` (hidden `graph` differs only in `pos`; Save says "Nothing to save").
- [ ] **Step 2: Run** them (`-k "palette or dragging or refused_wire or moving_a_node"`); expected FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): graph canvas, palette and wiring`.

---

### Task 16: Pop-ups, "Connect to…" and the keyboard path

**Files:** Create `static/js/rule_graph_dialogs.js`; Modify `static/css/rule_graph.css`, template.

**Interfaces:**
- Consumes: `RuleGraph` (Task 14), canvas events (Task 15), Task 13 `node_form` / `link_form` / `apply` / `connect` actions.
- Produces: clicking or pressing Enter on a node or link opens a `<dialog>` with the fragment from the server (title = type, focus on the name field, Escape closes, OK posts `apply`, shows `errors` under their fields and keeps the dialog open, or closes and calls `RuleGraph.update`); problems arrive in the fragment so they show under their field; Remove button (confirm through the existing `data-confirm` pattern); in a node pop-up each output port has a "Connect to…" `<select>` of legal targets (disabled options carry the refusal reason) and an input port lists its links with Remove; choosing a target posts `connect` then `RuleGraph.update`; fields with `data-show-field` hide and show without a round trip; focus returns to the node that opened the dialog.

- [ ] **Step 1: Write the failing browser tests:** `test_a_node_pop_up_edits_its_values_and_shows_a_problem_under_its_field` (a `ceiling` with no number: the problem list names it, Enter on the node opens the pop-up, the message sits under "Highest value", typing 100 and OK clears the problem); `test_four_decimals_are_refused_inside_the_pop_up`; `test_connect_to_wires_two_nodes_without_a_mouse` (Tab/Enter/arrow keys only, then the link exists); `test_a_problem_list_entry_opens_the_node_it_names`; `test_escape_closes_the_pop_up_and_returns_focus_to_the_node`.
- [ ] **Step 2: Run** them; expected FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(rescue): graph pop-up forms and keyboard connecting`.

---

### Task 17: Docs

**Files:** Modify `docs/ARCHITECTURE.md` (the `rules/` row: `graph/` format, catalogue, check, evaluator, dry run; adapters by `binds`; `service`, `rescore`, `library`, `editor_views`, `views`; delete the `schema`/`editor`/`editor_page` words), `docs/DESIGN.md` (replace the editor sentence of "Template library tab" at line 303; add "### Graph canvas (Rescue rule sets)" under Page layout components: palette, canvas, problem list, pop-up `<dialog>` forms, "Connect to…" as the keyboard alternative, drag is mouse-only, what a pop-up shows under a field), `docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md` (header note: "The definition format, the engine and the editor are superseded by 2026-12-05-rescue-rule-graph-design.md; the data model, library, versions, stage links and re-scoring stay"), `docs/superpowers/specs/2026-12-05-rescue-rule-graph-design.md` (link to the format doc and this plan; list the Findings above as "Resolved in the plan").

- [ ] **Step 1:** make the four edits.
- [ ] **Step 2:** `grep -rn "editor_page\|rules/schema\|rule_editor\|formula" docs/ARCHITECTURE.md docs/DESIGN.md` returns no stale reference; links resolve.
- [ ] **Step 3: Commit** `docs(rescue): rule graph architecture, design pattern and spec links`.

---

### Task 18: Browser tests and whole-branch verification

**Files:** Modify `tests/browser/test_rescue_rules.py` (keep "copy a library rule set from the stage templates tab" and the Rules card/re-score flow, converted to graphs; delete the form-editor tests); Create the end-to-end tests in `tests/browser/test_rescue_rule_graph.py`.

- [ ] **Step 1: Write the failing end-to-end test** `test_build_a_simulation_rule_set_from_nothing_fix_a_problem_save_and_judge_a_run`: from a Simulation stage's Rule sets tab create "My sim" (New card), open Edit, add `Count` (name "Score"), `Ceiling` and `Time` nodes from the palette; see "Final score needs a link" and the ceiling problem in the list; wire Score → Ceiling → Final.score and Time → Final.time with "Connect to…"; fix the ceiling in its pop-up (100); Save ("Saved."); "Use for this stage"; open the stage's judge page, post score 140, 5 min 3 s; assert the run score is 100 and time 303. (Bound inputs for a new rule set exist only when the node came with `binds`: the test builds the graph by copying "Rescue Simulation 2026" and removing nodes down to the same shape, so the bound `sim.score`/`sim.time` survive; assert the copy keeps them.) A second test `test_a_new_input_with_no_binds_is_a_note_and_stays_empty_during_a_run` adds a `Tick` node, sees the note, and the run still scores.
- [ ] **Step 2: Run** with the temporary LF copy of `scripts/browser-tests.sh` (`-k rescue_rule`); expected FAIL.
- [ ] **Step 3: Implement** what the tests reveal (fixes belong in the owning task's files).
- [ ] **Step 4: Whole-branch checks:** `uv run pytest` for every touched test file (`rescue/tests/test_rules_*.py`, `test_judging*.py`, `test_simulation_stage.py`, `tests/test_urls.py`, `core/tests/test_archive_lock.py`, `core/tests/test_no_db_only.py`, `core/tests/test_access_matrix*.py`), `ruff check`, `ruff format --check`, `makemigrations --check --dry-run`, `uv run python scripts/check_file_size.py`, the browser files; remove leftover `rcj-browser-*` containers and networks. Expected: all pass.
- [ ] **Step 5: Commit** `test(rescue): browser tests for the rule graph editor`.
- [ ] **Step 6: PR notes (do not open the PR here):** "Supersedes #592"; Merge Danger: old schema-1 rule sets are not converted, Portainer and local demos need a wipe (model fields unchanged, no migration edit); list the float-boundary scores; list the Findings.

---

## Self-Review

- **Spec coverage:** storage and format (T1, T11); catalogue and cardinality (T1); each check error and note (T2); evaluator with exact fractions, caps, rounding toward +∞, unbound defaults, `factorCount`, JSON `{n, d}` (T3, T4); parity fixtures before deletion and parity tests (T6, T9); bundled library incl. evacuation input (T8, T10, with the resolution in Findings); adapters by `binds` (T7); service, versions, library, copy_tournament, rescore, dry run on graphs (T5, T11); judging and breakdown readers (T11); editor canvas, palette, pop-ups, live check, problem list, keyboard path, no judge-screen preview or fields (T12–T16); deletions (T11); docs (T17); browser tests (T14–T18). The spec's Save-time dry run is T5 + T13.
- **Placeholder scan:** no step defers a decision; each says what exists after it.
- **Type consistency:** `Problem`, `Result`, `NodeError`, `read`, `canonical`, `check`, `evaluate`, `inputs_by_binds`, `observe(run_map, payload, graph)`, `compute(run, payload, graph)`, `GraphBuilder`, `RuleGraph.update/post/on` are named once and used the same way in later tasks.
- **Review Focus:** each of the five lines has its test in Tasks 3, 4, 7 (2, 5), 2 and 13 (3), 11 (1, 4).
- **Proportion:** tests and signatures, no bodies; the evaluator and check are ports of the spike, named as such.
