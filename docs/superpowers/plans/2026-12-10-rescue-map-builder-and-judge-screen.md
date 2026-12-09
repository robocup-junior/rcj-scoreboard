# Rescue map builder, judge-screen designer and judge flow: implementation plan

Spec: [../specs/2026-12-10-rescue-map-builder-and-judge-screen.md](../specs/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes: `project-map/judge-screen-prototype/index.html`.

Every slice is one PR, stacked on #595 (`feat/rescue-rules-graph`) and on the slice before it where it says so. Nothing is deployed and there is no production data, so the model changes are folded into `rescue/migrations/0001_initial.py` (AGENTS.md; Merge Danger: local demos and Portainer are wiped). Each PR links its issue with `Refs #N` or `Closes #N` (one keyword per issue) and claims the issue first (`gh issue edit N --add-assignee @me`). Source files stay under 1,000 lines (`scripts/check_file_size.py`); new modules go into the domain packages named below (docs/ARCHITECTURE.md): `rescue/rules/layout/` for the layout (data about a rule set) and a new `rescue/judge/` package for the judge runtime. New filters and tables follow docs/DESIGN.md § Filters and tables.

## Order and dependencies

```
S0 graph additions ─┐
S1 layout format ───┼─► S2 judge input → run values ─┬─► S3 map builder ──┐
                    │                                ├─► S4 designer ─────┤
                    │                                └─► S5 run list + start ─► S6 scoring screens ─► S7 summary + signatures ─► S8 offline ─► S9 cutover
```

S3 and S4 can be built in parallel after S2. S5 needs S2 only. Until S9 the three old judge screens keep working (S2 adds the new path next to the old one; parity tests prove both score alike).

## S0. Graph additions: Checkpoint reached and Showed up

**Goal.** The two input additions of the spec's "Proposed changes to the bundled graphs", so the judge screen has inputs for them.

**Changes.** `rescue/rules/library/rcj-rule-sets.json` (Line 2026): the `reached` tick field on `in_stretches`; nodes `c_reach.otherwise` (Number 0) and `c_reach.out` (If) between `t_stretch.points` and `t_stretch.out`; the `in_showed_up` tick and `c_showed.out` (If(showed up, 5, 0)) replacing the constant into `sum_raw`. Library version bump so "Update from library" offers it.

**Tests.** `rescue/tests/test_rules_graph_line_2026.py`: a stretch whose checkpoint was not reached pays 0; the same stretch reached pays tiles × points; without Showed up the score is 5 lower; the graph check has no error (notes only). Hand-computed values.

**Acceptance.** Re-scoring a stored run (which has no value for the new inputs) uses the `legacy` values from S1; until S1 lands the defaults make the stretches pay 0, so S0 and S1 merge together or S0's PR notes it.

**Size.** Small. **Depends on** #595.

## S1. Layout format, check and starter generator

**Goal.** The layout document of the spec, stored with the rule set version, validated, and generated for any graph.

**Adds.** `rescue/rules/layout/model.py` (read and canonicalize `{format, version, graph_hash, inputs, steps}`, version check, refuses a higher version like the graph model), `check.py` (problems: input without entry, entry for a removed input, mode not allowed for the input type, row source that does not fit the input, a field source missing, step references, an input in two steps, a sequence whose list has no row source; levels error / note as in the graph check), `starter.py` (generate a valid layout from a graph: from `binds` for the bundled sets, from input types otherwise: ticks → On the map with a Custom marker element, tick → side, count/capped → side, time → clock, list → row source `added` with judge fields), `catalogue.py` (the element kinds per league, their map location and which are placeable). The layout also carries `effective.from_round` (which runs of a round get a new version, spec D24) and a step's `also` list (inputs shown in the round with the evacuation zone, D19); there is no `stop_when` (D18). `rescue/rules/models.py`: `RescueRuleSetVersion.layout` JSONField (default `{}` = "generate the starter"), folded into `0001_initial.py`. `library.py` carries a layout beside each bundled definition (`rcj-rule-sets.json` key `layout`); copy-to-tournament and "Update from library" copy it. The content hash covers graph and layout.

**Tests.** `rescue/tests/test_layout_*.py`: read/canonicalize round trip; one test per check problem; the starter is valid for all seven bundled graphs and for a graph with a duplicated input (the duplicate is a to-do, not an error); legacy values.

**Acceptance.** `python manage.py check`, existing rules tests unchanged, new tests green; a stage's rule set always has a valid layout.

**Size.** Medium. **Depends on** #595.

## S2. Judge input to run values

**Goal.** The server side of the judge's data: a judge log v2 and the code that turns it into the graph's run values, without changing a screen.

**Adds.** `rescue/judge/values.py` (`build_values(layout, graph, map, inputs) -> {input node id: value}`: row sources `stretches`, `last_stretch`, `element:<kind>`, `added`; map-filled fields; judge fields; element ids `kind@x,y,z#n`; limits), `rescue/judge/rows.py` (the row builders that replace the adapters: Line stretches from the path, victims from Maze cells), `rescue/judge/log.py` (judge log v2: `inputs`, `events`, `clock`, `start`; read and clean; `InvalidJudgeLog` for unknown ids or out-of-limit values), `rescue/rules/service.py`: `compute_from_inputs(run, inputs, version)` next to `compute`. Elements: `RescueMap.definition.markers`, `tile.floating` (read by the map normalizers in `rescue/forms.py`; the file is large, put the new normalizing in `rescue/map_elements.py`).

**Tests.** Parity: for Line 2026 (S0), Line Entry, Maze 2026 and Simulation 2026, 300+ random runs scored by the old path (`observe` + binds) and by the new path give the same score and breakdown (the old path is the oracle until S9). Unit tests for each row source, for a field By the map and By the judge, for limits and unknown ids, for `legacy` values on a log without an entry.

**Acceptance.** Both paths agree; no template or view changes; `rescue/tests` green.

**Size.** Large; split: S2a values and rows (Line, Simulation), S2b Maze and the log.

**Depends on** S0, S1.

## S3. Map builder: Scoring mode

**Goal.** Place elements on a map, link inputs, decide modes, see the to-do.

**Adds.** `templates/rescue/map_editor.html` and `maze_map_editor.html`: the `Tiles | Scoring` toggle. `templates/rescue/_judge_inputs.html` and `static/js/rescue_judge_inputs.js`: the **shared inputs list** (one component, also used by S4, same rows, same counts, to-do for both "needs a way to be entered" and "needs a place in the flow", spec D22), `templates/rescue/_map_scoring.html` (stretches, victim rows, checks as Must fix / To do / Note), `static/js/rescue_map_scoring.js` (placing tools, live counts and checks; the editors' JS files are near the size limit, so this is a separate module that the two editors load), `rescue/rules/layout/views.py` (save links and modes: a POST that writes a new `RescueRuleSetVersion` layout, refused when someone else saved first, like the graph editor; the save dialog asks which runs get the version, `effective.from_round`, spec D24), `rescue/map_checks.py` (checks of a map against a layout), Custom marker and the floating tile attribute in the map editors, the locked-map behaviour (links editable, placing disabled).

**Note.** Open question 1 of the spec (one tool or two): if the organizer takes the review's recommendation, the link and mode controls move to S4's Judge screen tab and this slice shrinks to placing, the read-only "what the judge taps on this map" list and the map checks; nothing new is built.

**Tests.** Unit: map checks; saving links makes a version and leaves judged runs on the old one. Browser (`tests/browser/`): link a to-do input in one tap and see the count fall; place and remove a ramp and see the table and stretches change; locked map; keyboard path (arm a tool, move to a tile, Enter).

**Acceptance.** The prototype's Line and Maze builder behaviour; `Obstacle (tall)` (a duplicated input) can be linked and placed.

**Size.** Large; split S3a Line, S3b Maze.

**Depends on** S2.

## S4. Judge-screen designer

**Goal.** Order what the judge enters next to the map.

**Adds.** A tab "Judge screen" next to "Graph" on the rule set page (`templates/rescue/judge_layout.html`, `static/js/rescue_judge_designer.js`, `rescue/rules/layout/designer_views.py`): input statuses, flow, step cards (group / sequence), move/reorder/rename/remove with focus kept and announced, *Move to step ▾*, Undo/Redo, sequence settings (highlight, show elements, ask on No, also show in the evacuation round), the **1:1 side-panel preview** (the same renderer as S6, no map), checks (Must fix / To do / Note), Reset to starter in a menu with confirmation, "Editing version 3 · saving makes version 4" and the save dialog for D24. The "Unplaced inputs" fallback is defined here (appended to the side panel).

**Tests.** Unit: the operations as pure functions on the layout (`rescue/rules/layout/edit.py`); browser: reorder, add a sequence over a list, remove a step and see its inputs return to Not placed; keyboard reorder.

**Acceptance.** The prototype's designer; an organizer can rebuild the default Line flow from nothing.

**Size.** Medium. **Depends on** S2 (S3 for the "On the map" statuses, which only read the layout).

## S5. Run list and start screen

**Goal.** The judge's entry: their runs, the start screen with confirmations, the clock and No show. Online first.

**Adds.** `rescue/judge/views.py` (`MyRunsView`, `StartView`), routes under `.../rescue/judge/`, templates `rescue/judge/run_list.html`, `start.html`, the judge shell template (`nav_hide_sidebar`, the slimmer bar, judge-mode CSS `static/css/rescue-judge.css` with the darker orange token), `static/js/judge_clock.js`, `judge_start.js`. Confirmations and flags are written into `judge_log.start`; the run clock into `judge_log.clock`; Advance sets `running`, pins `rule_version`, sets *Showed up*; No show reuses `run_writes.set_no_show`. The clock follows spec D9 (the judge starts it, scheduled time and lateness shown, a logged start correction, no pause and no reset). The inspection gate and the photos (`inspection.Photo`, team photo) come from `inspection_gate.KIND` and `inspection/photos.py`. A seated judge reaches only their runs (`JudgeRunViewBase.has_required_role`).

**Tests.** Unit: list order and filter, a judge sees only theirs, a result-staff user sees all; Start pins the version and sets the status; the blocked-inspection rule; No show locks. Browser: Start flow, clock reaches the limit and offers No show, flag does not block.

**Acceptance.** The prototype's run list and start screen; the old judge screens still reachable from the Runs page.

**Size.** Medium. **Depends on** S2.

## S6. Scoring screens

**Goal.** The three scoring screens, generated from the layout.

**Adds.** `templates/rescue/judge/score.html` (shell: map + panel, tabs on a phone), `static/js/judge/` modules (each under 1,000 lines): `state.js` (event log, undo, history), `map_line.js`, `map_maze.js`, `panel.js` (steps, groups, sequences, selected-tile card), `clock.js` (start, end of game, left time, start correction), `keypad.js` (Simulation), `store.js` (tablet storage, kept simple here: sessionStorage; S8 swaps it). Views: `ScoreView` renders the bundle (layout, graph, map rows) as JSON in the page; `PUT draft` and `POST submit` endpoints exist from S5/S7 (draft here, online only). The pre-calculation is **not** in this slice: the footer shows the score after the server answers the draft (a small `POST preview`), replaced by the browser evaluator in S7.

**Tests.** Browser: tick an element on the map, undo it, mark a checkpoint not reached and answer *moved on* (later stretches stay open) and *run ended here* (later stretches fixed, one Undo), the evacuation round in the last stretch, End of game and then Check and sign, add victims in order (dead before live "does not count yet"), a phone tile sheet, Simulation keypad; Python: a bundle for each league renders and the draft endpoint is idempotent.

**Acceptance.** The prototypes' Line, Maze and Simulation scoring.

**Size.** Large; split S6a Line, S6b Maze and Simulation.

**Depends on** S2, S5.

## S7. Summary, signatures, submit; browser evaluator

**Goal.** The last screen and the score the judge sees before signing.

**Adds.** `static/js/judge/evaluate.js` (the exact evaluator in JavaScript, BigInt fractions, scalar and column values; the prototype's `engine.js` is the starting point), served the graph with the bundle; a **parity test**: `rescue/tests/fixtures/graph_parity.json` holds graph + values + the Python result, and a browser test evaluates the same in the page and compares (the existing browser test harness already runs real pages). `rescue/judge/signatures.py` + model `RunSignature` (the captain's step is a full-screen view with no default choice; a score change after signing deletes the captain's row; `signed_score` is stored and a server difference flags the run for the head judge, spec D13 and D21) (folded into `0001_initial`), the summary page `rescue/judge/summary.html`, `static/js/judge/signature_pad.js` (pointer events, typed-name fallback), submit: the server recomputes with `compute_from_inputs` and stores `SCORED` or `SIGNED`; the score compare ("needs re-sign"). Run page shows signatures.

**Tests.** Parity (above). Unit: submit statuses (judge only → Scored, both → Signed, captain cannot sign → Scored with the reason), a changed server score flags needs re-sign, a locked run refuses. Browser: draw both signatures, submit.

**Acceptance.** The prototype's summary; JS and Python agree on every fixture.

**Size.** Medium-large. **Depends on** S6.

## S8. Offline and flaky wifi

**Goal.** What the spec's table says.

**Adds.** A service worker (`static/js/judge/sw.js`, scope the judge routes) caching the app shell and the bundles of the next three runs; IndexedDB event store replacing sessionStorage in `store.js`; the sync loop (`PUT draft` with sequence numbers, retry with backoff, `409` handling); the six sync pill states (including "not saved" when storage fails, a 10 s delay before "waiting for wifi", a run-list banner, logout blocked while anything is unsent, persistent storage requested); the queued submit and No show; "Ready offline" on the list; install as a home-screen page (manifest).

**Tests.** Browser with the network cut and restored (Chromium offline mode): tick offline, reload, the ticks are still there; reconnect, the server draft catches up; submit offline is queued and delivered; two devices on one run get the 409 message. Unit: the draft endpoint (idempotent, highest seq, 409).

**Acceptance.** The table in "Offline and flaky wifi" holds in the browser tests.

**Size.** Large. **Depends on** S7.

## S9. Cutover and cleanup

**Goal.** One mechanism.

**Changes.** Delete `judge_line.html`, `judge_maze.html`, `judge_simulation.html`, `_judge_base.html`, `rescue/judging_line.py`, `judging_maze.py`, `judging_simulation.py`, `static/js/rescue_judge_*.js`, the league adapters (`rescue/rules/adapters/*`), `binds` from the graph format and the editors (the check's "no link" note becomes the layout's to-do), the old `judge_log` reader (re-scoring of runs judged with the old log is dropped with the old data, nothing is deployed), the test oracle uses. Docs: DESIGN.md "Judge mode" section (sizes, the darker orange, the sync pill), ARCHITECTURE.md (`rescue/judge/`, `rescue/rules/layout/`), `docs/GLOSSARY.md` (Element, Link, Mode, Step, Layout). The Runs page's "Judge" buttons open the new run list.

**Tests.** The full rescue suite and browser tests; `scripts/check_file_size.py`.

**Size.** Medium (mostly deletions). **Depends on** S8.

## Risks

| Risk | Mitigation |
|---|---|
| The JavaScript evaluator and the Python one drift | Shared fixtures in both test suites, the same list the graph math tests use; a new node type fails both until implemented in both |
| Service worker and IndexedDB behave differently on the judges' tablets | The offline tests run in Chromium; add one manual checklist for iPad Safari and Android Chrome to the PR (the spec's Open question 5) |
| The map editor JS files are at the size limit | S3 adds a separate module and a shared partial; no growth of the editors |
| A designer layout that cannot score | The check refuses on save; unplaced inputs fall back to "Other inputs" so judging never 500s |
| Stretch rows differ between maps of one stage | The designer check lists rows per map; the judge's sequence reads the map's own rows |
