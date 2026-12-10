# Rescue judge screen, map builder, element types and public designers: implementation plan

Spec: [../specs/2026-12-10-rescue-map-builder-and-judge-screen.md](../specs/2026-12-10-rescue-map-builder-and-judge-screen.md). Prototypes: `project-map/judge-screen-prototype/index.html`.

Every slice is one PR, stacked on #595 (`feat/rescue-rules-graph`) and on the slice before it where it says so. Nothing is deployed and there is no production data, so the model changes are folded into `rescue/migrations/0001_initial.py` (AGENTS.md; Merge Danger: local demos and Portainer are wiped). Each PR links its issue with `Refs #N` or `Closes #N` (one keyword per issue) and claims the issue first (`gh issue edit N --add-assignee @me`). Source files stay under 1,000 lines (`scripts/check_file_size.py`); new modules go into the domain packages named below (docs/ARCHITECTURE.md): `rescue/rules/layout/` for the layout (data about a rule set), `rescue/judge/` for the judge runtime, `rescue/maps/` for map geometry code (`maze_linear.py`). New filters and tables follow docs/DESIGN.md § Filters and tables.

## Order and dependencies

```
                 ┌─► M1 maze linear / floating (Python + JS + tests) ───────────┐
#595 ─┬─ (S0 dropped: the rules do not change)                                         │
      │                      ├─► S2 judge input → run values ─┬─► S3 map builder (places elements) ◄─ M1, S1
      ├─ S1 layout + element types ─┘                          ├─► S4 Judge screen tab (4a pages, 4b elements, 4c templates)
      │                                                        └─► S5 run list + start ─► S6 scoring ─► S7 summary + server check ─► S8 offline ─► S12 cutover
      ├─ R1 rule change re-scores every run (audit trail)   (independent)
      └─ P1 public designers (Line, Maze)   (independent of S*, needs M1 for Maze)
      └─ P2a worlds on a Simulation stage ─► P2b Erebus bundle + bridge
```

M1, R1 and P1 only need #595 and can start at once. S3 and S4 can be built in parallel after S2. S5 needs S2 only. Until S12 the three old judge screens keep working (S2 adds the new path next to the old one; parity tests prove both score alike).

## S0. Dropped

The two graph additions of the first design (Checkpoint reached, Showed up) are not built: the organizer wants no change to the rules or the bundled graphs (spec D36, D37; PR #620 closed). *Checkpoint reached* is a judge-screen control in S1 / S2 / S4a; *Showed up* follows from advancing (S5). Line 2026 pays every stretch as it does today and adds its 5 points to every scored run.

## M1. Maze: linear and floating tiles (computed)

**Goal.** Port the old CMS algorithm (`mazeLinear.js`, MIT) so `isLinear` and `reachable` are computed from walls, black tiles and the start tile, never set by hand (spec D16).

**Adds.** `rescue/maps/maze_linear.py` (`recalculate(definition)`: the lattice, virtual walls around black tiles and the start tile, the wall-chain recursion, floor changes, the reachability flood; keep the MIT notice and credit), `static/js/rescue_maze_linear.js` (the same, for the live overlay), both fed by the cases of the CMS `test/mazeLinear.test.js` (outer-wall tiles linear and the middle floating; walls joined to the outer wall; walls that do not touch it stay floating; a black tile counts as walled; closed-off tiles not reachable; an elevator makes the other floor reachable; nothing before a start tile). `rescue/forms.py` `normalize_maze_map_definition` calls `recalculate` on save and drops a client-sent `isLinear`. The maze adapter (`rescue/rules/adapters/maze.py`) reads the tile type from `isLinear` instead of the judge's `is_linear`; the old judge UI's per-tile tick is replaced at once by a read-only "Linear tile" / "Floating tile" pill, as a tick the server ignores would be a dead control (decided while building M1).

**Tests.** The CMS cases as pytest fixtures (the maps drawn as text, as the CMS does) plus 70 seeded random maps with black tiles, several floors and elevators, whose expected rows were produced by the CMS file itself (run with node) and are stored in `rescue/tests/fixtures/maze_linear.json`; a browser test checks the JavaScript port against the same file (parity: same result in both); a victim on a linear and on a floating tile scores 5 / 15 (letter) and 10 / 30 (cognitive) through the graph.

**Acceptance.** Saving a maze map stores `isLinear`; existing maps need no migration; the judge screen no longer asks for it.

**Size.** Medium. **Depends on** #595.

## S1. Layout format, element types, starter generator

**Goal.** The layout document of the spec (element types, input placement, pages), stored on the rule set (its score-affecting part hashed into the rule version, spec D31), validated, and generated for any graph.

**Adds.** `rescue/rules/layout/model.py` (read and canonicalize `{format: "rcj-judge-layout", version: 2, graph_hash, element_types, inputs, pages}`; refuses a higher version like the graph model), `check.py` (problems: an input on no page and not on the map; an entry for a removed input; how-entered not allowed for the input type; a list input with no row source; a scored element type whose input is missing or of the wrong kind; values for a field the input does not have; a sequence whose list has no row source; levels Must fix / To do / Note), `starter.py` (generate a valid layout from a graph: from `binds` for the bundled sets, from input types otherwise: `ticks` → a custom marker element type placed on the map, tick → panel, count/capped → panel, time → clock, list → row source `added` with judge fields), `catalogue.py` (the built-in element types per league with their CMS tile fields and which are placeable: Line gap / intersection / seesaw from the tile, speed bump, obstacle, ramp, checkpoint; Maze checkpoint, speed bump, ramp, stair, blue tile, the four victim kinds, black tile, start, exit, wall). `rescue/rules/models.py`: `RescueRuleSet.layout` JSONField (default `{}` = generate the starter), folded into `0001_initial.py`; the version's content hash covers the graph and the score-affecting part of the layout only (element-type values and flags), so a label change creates no version. `library.py` carries a layout beside each bundled definition (`rcj-rule-sets.json` key `layout`); copy-to-tournament and "Update from library" copy it. `RescueLayoutTemplate(tournament null = committee, name, league_type, description, layout)` for the Templates section (S4c). `controls` in the layout model (D36): `model.py` reads and canonicalizes `controls` (id, label, kind `yesno`, per `round`/`once`, `fills`, `when` rules with the actions `advance`, `add`, `set`); `check.py` gets the control problems of the spec ("Controls and conditions"); `starter.py` writes *Checkpoint reached* with the one rule "Yes → advance" for a Line graph (no score effect, so the starter changes no score) and fills it into `in_stretches.reached` where the graph has that field (Line Entry); the score-affecting part of the layout hash includes the `add` and `set` rules.

**Tests.** `rescue/tests/test_layout_*.py`: read/canonicalize round trip; one test per check problem; the starter is valid for all seven bundled graphs and for a graph with a duplicated input (the duplicate is a to-do, not an error); control rules (valid and each check problem of "Controls and conditions"); a built-in element type reset.

**Acceptance.** `python manage.py check`; existing rules tests unchanged; a stage's rule set always has a valid layout.

**Size.** Medium. **Depends on** #595.

## R1. A rule change re-scores every run of the stage (audit trail)

**Goal.** Spec D24: saving a new rule version re-scores every run of the stage, played and signed ones included; the re-scored value is official and rankings use it; the run keeps the history.

**Changes.** `rescue/rules/rescore.py`: `plan()` no longer skips signed runs or hand-corrected runs: the new value overwrites a hand correction and `score_history` keeps the old value, marked "corrected by hand"; it keeps skipping runs without a judge log (listed). `apply()` runs when a rule version is saved for a stage (today the Re-score page does it on request: it stays as the preview with the list of changing runs), writes `score`, `raw_score`, `rule_version`, appends `{rule_version, score, at}` to `judge_log["score_history"]`, and records `signatures.signed = {score, rule_version, at}` once at signing (S7 writes it). The run page and run list read `score_history`: a "Rules changed" pill and "Signed with 420 under rules version 3 · now 435 under version 4". The rule set save dialog (graph editor now, Judge screen tab in S4) says how many scores change. Rankings read `score` as today. Signatures and status are never touched.

**Tests.** A signed run is re-scored and keeps `signed`; a hand-corrected run is overwritten and its history has the corrected value; the history has both entries; rankings use the new score; a run with no judge log stays and is listed; the dialog counts match.

**Acceptance.** Changing a constant in the graph and saving updates every run of the stage; the run page shows the audit line.

**Size.** Medium. **Depends on** #595.

## S2. Judge input to run values

**Goal.** The server side of the judge's data: a judge log v2 and the code that turns it into the graph's run values, without changing a screen.

**Adds.** `rescue/judge/values.py` (`build_values(layout, graph, map, inputs) -> {input node id: value}`: row sources `stretches`, `last_stretch`, `element:<type>`, `added`; map-filled fields from the element type's `values` and the computed tile type; judge fields; element ids `type@x,y,z#n`; limits), `rescue/judge/rows.py` (the row builders that replace the adapters: Line stretches from the path, victims from Maze cells), `rescue/judge/log.py` (judge log v2: `start`, `clock`, `inputs`, `events`, `signatures`; read and clean; `InvalidJudgeLog` for unknown ids or out-of-limit values), `rescue/rules/service.py`: `compute_from_inputs(run, inputs)` next to `compute`, always with the stage's current version. Element types the organizer adds are stored in `RescueMap.definition.elements` (read by the map normalizers; put the normalizing in `rescue/maps/elements.py`, `rescue/forms.py` is large). `rescue/judge/controls.py`: derive the input values from the layout's control rules and the log's control values (add sums, set replaces, set beats add, later control wins, clamped to the input limits); `values.py` applies it after the judge's own entries and before `evaluate()`; the judge log v2 holds `controls` (values and events), never the effects. `rescue/tests/fixtures/judge_controls.json` holds the cases (also run through the JavaScript copy in S6).

**Tests.** Parity: for Line 2026, Line Entry, Maze 2026 and Simulation 2026, 300+ random runs scored by the old path (`observe` + binds) and by the new path give the same score and breakdown (the old path is the oracle until S12). Unit tests for each row source, a field from the map and from the judge, limits, unknown ids, a log without an entry for a control, and an element type that assigns values to a victims row.

**Acceptance.** Both paths agree; no template or view changes; `rescue/tests` green.

**Size.** Large; split S2a values and rows (Line, Simulation), S2b Maze (with M1) and the log.

**Depends on** S1, M1 (Maze).

## S3. Map builder: Geometry | Elements (places elements only)

**Goal.** Place elements from the element types on a map; Maze shows the computed linear / floating tiles live. Nothing about inputs is decided here (spec D22).

**Adds.** `templates/rescue/map_editor.html` and `maze_map_editor.html`: the `Geometry | Elements` toggle. `templates/rescue/_map_elements.html` (the palette generated from the layout's element types, read only with a link to the Judge screen tab; "What the judge taps on this map"; the stretches (Line) and victim rows with points by tile type (Maze); the checks as Must fix / To do / Note with one line "Judge screen: N inputs are not set up yet"), `static/js/rescue_map_elements.js` (placing, tile inspector "Add element ▾", keyboard grid, live regions; the editors' JS files are near the size limit, so this is a separate module), `rescue/maps/checks.py` (checks of a map against a layout, unreachable tiles, no start tile), the Maze overlay (hatched floating tiles, the word per tile, counts) from M1's JavaScript, black tiles drawn as "no entry", the locked-map behaviour (alert with Duplicate map, placing disabled).

**Tests.** Unit: map checks; saving a map stores `elements` and `isLinear`. Browser: place and remove a ramp; place a victim and see the points by tile type; move a wall and see the overlay change; keyboard path (arm a type, move to a tile, Enter); locked map.

**Acceptance.** The prototypes' Line and Maze builders; a custom element type from S4b can be placed.

**Size.** Large; split S3a Line, S3b Maze.

**Depends on** S1, M1 (Maze); S2 for the checks that read the layout rows.

## S4. Judge screen tab

The rule set page gets `Graph | Judge screen`; the Judge screen tab has `Pages | Elements | Templates`. Shared: `rescue/rules/layout/views.py` (save the layout, refused when someone else saved first like the graph editor; D31: a layout-only save saves directly and bumps nothing, "Saved. No score changes."; a change the evaluator reads opens "Save and re-score N runs?" with the effect counted (R1)), `templates/rescue/judge_layout.html`.

### S4a. Pages (the designer)

**Adds.** `templates/rescue/judge_layout_pages.html`, `static/js/rescue_judge_designer.js` (+ modules under 1,000 lines each): the page switcher Start / Scoring / Summary and signing; the **live preview** that renders the real page components in a device frame (Tablet landscape / portrait / Phone) with sample data, using the same renderer as the judge screens (S6) in design mode; hover outlines, focusable regions, the **docked inspector panel** at the side (D34: selecting a region, by clicking it in the preview or from Checks / Not placed, shows its settings there; the Not placed and Checks cards stay visible) with the settings of the spec (limits, the Time limit (D35) and the input Advance sets are read only, D32) (labels, which input it fills, limits, show points per try, what one round is per, ask on No, evacuation zone in the last round, map elements, victims limits, summary groups and order, the captain's agreement text); the Not placed to-do and "Add to…"; checks; Undo / Redo (the button names what it undoes); two outline styles (editable / fixed) on by default, one Tab stop with arrow keys between regions, `beforeunload` with unsaved changes; `Fit | Actual size` and a State pick list; one count function shared with the map builder; "Preview as the judge…". `rescue/rules/layout/edit.py`: the operations as pure functions on the layout. The **inspector** (D34) shows a selected control's label, place and its **"When <control> is <value> → <action>" list** (actions: advance, add N to an input, set an input to a value; add and remove a rule or an action; the input picker offers the graph's Count, Capped count and List number/count fields), with the "Changes scores" pill on a rule that touches a score; *Add a control* in the Pages designer. `rescue/rules/layout/edit.py` gets the operations (add control, add / remove rule, add / remove action).

**Tests.** Unit: the operations; browser: click a region, change a label, see it in the preview; move an element type from the map to the panel; add a Not placed input to a page; keyboard (Tab through regions, Enter, Esc); Undo. Add a control, add "No → add 1 to Lack of progress", see the preview's stepper show +1 for a "No" round and the Changes scores pill; Undo removes the rule.

**Size.** Large. **Depends on** S1 (data), S6's renderer (build the renderer first in S6 and share it, or ship S4a after S6a).

### S4b. Elements

**Adds.** The element type list and form (`judge_layout_elements.html`, `static/js/rescue_element_types.js`): name, colour, symbol, where it goes, scored by (picker of the graph's inputs; for a list input its fields and the values the type assigns), how the judge enters it, flags (*Robots may not enter*, *Counts as a wall for linear / floating*), reset built-ins to the committee's values, delete custom types unless placed, "Used on N maps", the "How it is computed" dialog for Maze. `rescue/rules/layout/element_types.py`: validation (a victim kind must assign values for every field of its list that the map side fills).

**Tests.** Add a victim kind with its values and see the row built from a placed element carry them; a black tile type excludes the tile from reachability and counts as a wall in `recalculate`; deleting a placed type is refused.

**Size.** Medium. **Depends on** S1, M1.

### S4c. Templates

**Adds.** The Templates section: list (this league's committee templates and own), description and structure sketch, "Preview" (the template in the Pages preview, nothing written) and "Replace the judge screen" (the confirm lists what changes; never removes an element type placed on a map; toast with Undo; origin shown under the title and "Update available · See what changed · Update" when the committee changes it), "Save the current judge screen as my template", rename, delete; the committee templates ship in `rescue/rules/library/rcj-layout-templates.json` and load with the library (`library.py`), like the rule sets.

**Tests.** Use a template on a graph with a duplicated input (it stays Not placed); save and reuse one's own; a committee template is not deletable.

**Size.** Small-medium. **Depends on** S1.

## S5. Run list and Start page

**Goal.** The judge's entry: their runs, the Start page with confirmations that block, the clock with its confirm pop-up, and No show. Online first.

**Adds.** `rescue/judge/views.py` (`MyRunsView`, `StartView`), routes under `.../rescue/judge/`, templates `rescue/judge/run_list.html`, `start.html`, the judge shell template (`nav_hide_sidebar`, the slimmer bar, judge-mode CSS `static/css/rescue-judge.css` with the darker orange token), `static/js/judge_clock.js`, `judge_start.js`. Confirmations and **blocks** are written into `judge_log.start` (D28: Not correct blocks; Check again reloads; **no override for anyone**, the server refuses Advance while a check is blocked); the clock into `judge_log.clock` (D9: Start with a confirm pop-up, no pause and no reset, End of game, a logged start-time correction; the limit is read from the graph's Time input). Advance sets `running` (the run counts as showed up, below); No show reuses `run_writes.set_no_show`. The inspection gate and photos come from `inspection_gate.KIND` and `inspection/photos.py`. A seated judge reaches only their runs (`JudgeRunViewBase.has_required_role`). **Showed up (spec D37, no graph input):** a run the judge never advances stays a no show (score 0, the existing No show); Advance makes it count as showed up and, where the graph has its own *Showed up* input (Line Entry), sets that input to yes; Line 2026's constant 5 is added when the run is scored.

**Tests.** Unit: list order and filter, a judge sees only theirs, result staff see all; a blocked check refuses Advance on the server too, for every user including result staff; End of game records the time; No show locks. Browser: Start pop-up, the clock reaches the limit and offers No show, Not correct blocks and Check again clears it. Advance then Submit on Line 2026 with nothing scored gives 5; a run never advanced and set to No show scores 0; on Line Entry 2026 Advance sets `in_showed`.

**Acceptance.** The prototype's run list and Start page; the old judge screens still reachable from the Runs page.

**Size.** Medium. **Depends on** S2.

## S6. Scoring screens

**Goal.** The three scoring screens, generated from the layout.

**Adds.** `templates/rescue/judge/score.html` (shell: map + panel; phone panel-first with a tile sheet), `static/js/judge/` modules (each under 1,000 lines): `state.js` (event log, undo, history), `map_line.js`, `map_maze.js`, `panel.js` (rounds, victims, selected-tile card), `clock.js`, `keypad.js` (Simulation), `store.js` (sessionStorage first; S8 swaps it), and the **renderer** shared with the designer's preview (S4a). **No element list in the panel** (D8); phone tile sheet. Views: `ScoreView` renders the bundle (layout, graph, map rows) as JSON in the page; `PUT draft` online only. The pre-calculation is **not** in this slice: the footer shows the score after the server answers a small `POST preview` (the server's number; S7 adds the browser evaluator). `static/js/judge/controls.js` (the browser copy of `rescue/judge/controls.py`, same fixtures): a control's tap writes the control event; the derived value shows in the stepper ("+1 from Checkpoint reached: No", locked for *set*); *advance* moves to the next round.

**Tests.** Browser: tick an element on the map and undo it; mark a checkpoint not reached and answer *moved on* and *run ended here*; the last round with victims in order (dead before live "does not count yet") and the exit; End of game then Check and sign; a phone tile sheet; blue tile visits; the black tile is not scorable; the Simulation keypad. Python: a bundle for each league renders and the draft endpoint is idempotent. Control rules: "No" adds a lack of progress and "Yes" again removes it; Undo takes it back; the browser and `rescue/judge/controls.py` give the same values on `judge_controls.json`.

**Acceptance.** The prototypes' Line, Maze and Simulation scoring.

**Size.** Large; split S6a Line (with the shared renderer), S6b Maze and Simulation.

**Depends on** S2, S5.

## S7. Summary, signatures, server check; browser evaluator

**Goal.** The last page and the number the judge and the captain sign.

**Adds.** `static/js/judge/evaluate.js` (the exact evaluator in JavaScript, BigInt fractions; the prototype's `engine.js` is the starting point), served the same graph version as the server; a **parity test**: `rescue/tests/fixtures/graph_parity.json` holds graph + values + the Python result, and a browser test evaluates the same in the page and compares. `rescue/judge/signatures.py` + model `RunSignature` (the captain's step is a full-screen view with no default choice; a score change after signing deletes the captain's row), the page `rescue/judge/summary.html`, `static/js/judge/signature_pad.js` (pointer events, typed-name fallback), **`POST check`**: Check and sign sends the entries, the server returns its number and breakdown, the page shows "Checked by the server · 420 ✓"; offline it shows "Calculated on this tablet"; on submit the server recomputes with the current rules, stores `signatures.signed = {score, rule_version, at}`; a difference flags the run for the head judge and the server's number is official. The summary and run page show `score_history` (R1).

**Tests.** Parity (above). Unit: submit statuses (judge only → Scored, both → Signed, captain cannot sign → Scored with the reason); a changed server score keeps the server's number and flags the run; a locked run refuses; `check` stores nothing final. Browser: draw both signatures, submit, offline queue.

**Acceptance.** The prototype's summary with its three server states; JS and Python agree on every fixture.

**Size.** Medium-large. **Depends on** S6, R1.

## S8. Offline and flaky wifi

**Adds.** A service worker (`static/js/judge/sw.js`, scope the judge routes) caching the app shell and the bundles of the next three runs; an IndexedDB event store replacing sessionStorage in `store.js`; the sync loop (`PUT draft` with sequence numbers, retry with backoff, `409` handling); the six sync pill states (a 10 s delay before "waiting for wifi", a run-list banner, logout blocked while anything is unsent, persistent storage requested); the queued submit and No show; a bundle-version check on every sync with the "The rules changed. Reload the screen" banner (spec: judges mid-run); "Ready offline" on the list; a manifest for installing to the home screen.

**Tests.** Browser with the network cut and restored (Chromium offline mode): tick offline, reload, the ticks are still there; reconnect, the server draft catches up; submit offline is queued and delivered; two devices on one run get the 409 message; a rule change mid-run shows the banner and keeps the entries.

**Size.** Large. **Depends on** S7.

## P1. Public map designers (`/service/`)

**Goal.** The old CMS's `/service`: map designers reachable without login, as the committee asked.

**Adds.** `core` public route group `service/` (`rescue/public/views.py`, `templates/rescue/public/service_home.html`): the landing page, **our Line and Maze builders first**, then the Simulation world editor (served by us, P2b; a link to the committee's site until it is built). The Line and Maze builders get a **public mode** (the main point of this slice): Geometry and the Elements palette of the committee's standard element types, read only (no rule set, so no custom types or inputs), the map kept in the browser (`localStorage`), import / export JSON (CMS compatible), PNG, scoresheet PDF where it exists (`map_render.py`); the Maze overlay shows the computed linear / floating (M1). The editors' JS reads and writes the definition through a small adapter (`form hidden field` in a tournament, `localStorage` in public mode). Nothing is stored on the server for anonymous use.

**Tests.** The public pages render without login; import a CMS JSON and export it unchanged for the built-in kinds; a refresh keeps the map; no write endpoint is reachable anonymously.

**Size.** Medium. **Depends on** #595 (M1 for the Maze overlay).

## P2. Simulation worlds

**Goal.** A Simulation stage owns worlds; a run may name one (optional); the judge screen stays panel only and shows the world's name. The editor is **served by us, unmodified** (spec D33): P2a does not need it; P2b serves it and waits for the maintainers to settle the repository licence.

### P2a. Worlds on a Simulation stage

**Adds.** The Simulation stage type owns worlds (`MAP_STAGE_TYPES` includes it; `RescueMap.definition` holds the Erebus map JSON with its `rules` year); a Worlds list and a World page: name, rules year, `Download JSON`, "Used by N runs", locked once runs are judged, **Upload world** (JSON exported from the Erebus editor; server-side validation of shape and size only); runs of a Simulation stage may name a world (optional); the judge screen shows its name. Until P2b, `/service/` links to https://world.erebus.rcj.cloud/.

**Tests.** Upload a world and name it on a run; a locked world refuses changes; a Simulation run keeps working without a world; an invalid file is refused with a message.

**Size.** Medium. **Depends on** #595.

### P2b. Serve and embed the Erebus editor

**Adds.** 1. **Upstream first**: a *host mode* pull request to robocup-junior/erebus-world-editor (`?host=1`: `erebus:ready`, `erebus:load`, `erebus:changed`, `erebus:export`); until it merges the bundle is built from a fork pinned by commit. 2. `scripts/build_erebus.sh` builds the editor (`npm ci && npx vite build --base ./`) into `static/erebus/` (not committed; built in the Docker image and CI), served under `/service/simulation/` with the editor's cache headers; a visible "Source and licence" link (AGPL-3.0-or-later) and the pinned source commit. 3. The public page embeds the bundle; the World page embeds it with `Save to this stage`, `Duplicate`, `Download .wbt`. 4. Licence note in the repository docs and the About page; this repository's own licence is settled with the committee before any code is combined.

**Tests.** Browser: open the bundle, load a world through the bridge, change it, `Save to this stage` stores JSON, reopen shows it; locked world; the `.wbt` download comes from the editor.

**Size.** Large (integration and build). **Depends on** P2a and the maintainers settling the repository licence (spec, Licence of the served Erebus bundle).

## S12. Cutover and cleanup

**Goal.** One mechanism.

**Changes.** Delete `judge_line.html`, `judge_maze.html`, `judge_simulation.html`, `_judge_base.html`, `rescue/judging_line.py`, `judging_maze.py`, `judging_simulation.py`, `static/js/rescue_judge_*.js`, the league adapters (`rescue/rules/adapters/*`), `binds` from the graph format and the editors (the check's "no entry" note becomes the layout's to-do), the old `judge_log` reader, the oracle uses. Docs: DESIGN.md "Judge mode" section (sizes, the darker orange, the sync pill), ARCHITECTURE.md (`rescue/judge/`, `rescue/rules/layout/`, `rescue/maps/`), `docs/GLOSSARY.md` (Element type, Element, Layout, Round, Template). The Runs page's "Judge" buttons open the new run list.

**Tests.** The full rescue suite and browser tests; `scripts/check_file_size.py`.

**Size.** Medium (mostly deletions). **Depends on** S8, S4.

## Risks

| Risk | Mitigation |
|---|---|
| The JavaScript evaluator and the Python one drift | Shared fixtures in both suites; a new node type fails both until implemented in both; the server's number always wins (D21) |
| The maze algorithm is ported with a subtle difference | The CMS test cases become fixtures in Python and JavaScript; both must agree |
| Service worker and IndexedDB behave differently on the judges' tablets | The offline tests run in Chromium; one manual checklist for iPad Safari and Android Chrome in the PR |
| Re-scoring signed runs surprises captains | The run shows the audit line, signatures stay untouched, the save dialog says how many scores change before saving |
| AGPL and the Erebus bundle | Unmodified separate bundle, source link and licence file served with it, upstream host-mode PR; the repository's own licence settled by the maintainers before P2b merges |
| The map editor JS files are at the size limit | New modules for elements and linear; the editors do not grow |
| A layout that cannot score | The check refuses on save; unplaced inputs fall back to "Other inputs" so judging never 500s |
| Stretch rows differ between maps of one stage | The designer check lists rows per map; the judge's sequence reads the map's own rows |
