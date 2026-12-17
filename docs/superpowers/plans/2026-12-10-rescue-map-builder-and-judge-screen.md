# Rescue judge screens: implementation plan (one pull request)

**Status (2026-12-17).** Built on `feat/judge-screens` in this order: step 1 (models, templates, the stage's screen, `bundle`), steps 2 and 3 (designer; judge pages, signing, reopen, My schedule) by four parallel slices, then step 5 (the Runs page's Judge button opens the new pages; `judge/` and `judge-maze/` redirect to the Start page; the Line and Maze judge pages, their adapters and tests are deleted). Step 4 (polish and the design review) follows the screenshots.

Spec: [../specs/2026-12-10-rescue-map-builder-and-judge-screen.md](../specs/2026-12-10-rescue-map-builder-and-judge-screen.md), section "Round 12" (D106 to D117), which replaces what it contradicts in the rounds before it. Shape: [Shape 32](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/32) (its must-haves and the prototypes `judge-flow.html` and `judge-screen-designer.html`, kept locally in `.worktrees/proto-32/prototypes/shape-32/`). Offline judging is [Shape 38](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/38), not this plan.

This plan replaces the earlier slice plan (S0 to S12, M1, R1, P1, P2). What of it is on main and is reused here:

| Earlier slice | On main | Used here |
|---|---|---|
| M1 maze linear / floating | `rescue/maps/maze_linear.py`, `static/js/rescue_maze_linear.js` | Maze victims' tile type |
| S1 layout format, starter, checks | `rescue/rules/layout/` (`model.py`, `starter.py`, `check.py`) | The rule set keeps `inputs` and `controls` (D108) |
| S2 judge input to run values | `rescue/judge/` (`log.py`, `values.py`, `rows.py`, `controls.py`, `perfect.py`) | Every screen scores through `build_values`; Tick everything through `perfect_inputs` (D59) |
| S3 map builder, element library | `rescue/maps/`, `rescue/elements/` | Element types the screen links to (D110) |
| R1 re-score | `rescue/rules/rescore.py` | Saving a control rule (D108) |

## Shape of the work

**One pull request** on `feat/judge-screens` (D116), built in the steps below. Commit as often as is useful, intermediate commits included; each step ends with a commit that passes `ci-local --impact`. Rules that hold throughout:

- **One new migration**, `rescue/0004_judge_screens`, depending on `rescue/0003_run_numbers` (renumber it if main gains a `rescue` migration before the merge). Every later model change of this PR is folded into it. Schema only (spec, Data).
- Source files at most 1,000 lines (`scripts/check_file_size.py`); new modules in their domain package (`docs/ARCHITECTURE.md`): `rescue/judge/` for the screen, the runtime and its views, `rescue/rules/library.py` next to the rule set library for templates.
- Filters and tables follow `docs/DESIGN.md` § Filters and tables. Judge pages use judge sizing (16 px text, 48 px targets, 56 px main controls) on the app's tokens.
- Tests: each rule once, at the lowest level that sees it (repo `AGENTS.md` § Tests). New routes go into `core/tests/access_matrix_declarations.py`, not a 403 test per role. Browser tests only for JS, focus and layout.
- The old Line and Maze judge pages keep working until step 5.

## Step 1. Models, templates, the stage's judge screen

**Adds.**
- `rescue/judge/models.py` (or `rescue/models.py` if the app keeps one models module; follow what `rescue/rules/models.py` does): `RescueJudgeScreen` (stage OneToOne, `layout` JSON, `template` FK null, `template_hash`, `updated_at`), `RescueJudgeScreenTemplate` (name, league type, year, variant, notes, layout, `source_hash`), `RunSignature` (run, role, name, image, `signed_at`, `agrees`, comment, `cannot_sign_reason`; unique per run and role; spec, Data: kept out of `judge_log` so lists, rankings and re-scores do not load images). Migration `rescue/0004_judge_screens`.
- `rescue/judge/screen.py`: read and canonicalize the judge screen format (`rcj-judge-screen`, version 1; refuse a higher version like `layout/model.py`); `for_stage(stage)` (the stage's screen, created from the matching template on first read); `link(screen_layout, graph, map_types)` (fills links by id, the rest *Not linked*); `todos(stage)` (rule inputs on no page and not tapped on the map, unlinked elements and chips; one function for the designer, the tile and the Rules page, D112).
- `rescue/rules/library.py`: template loading beside the rule sets (`load_bundled_templates`, `template_for(rule_set)`), the bundled file `rescue/rules/library/rcj-judge-screen-templates.json` with templates for Line 2026, Line Entry 2026, Maze 2026 and Maze 2027 (from the prototypes' pages: start checks, Scoring sections with Lack of progress, Checkpoint reached, Victims in the order rescued, Exit bonus reached; links empty). Site admin pages for the templates like the rule set library's (`SiteAdminRequiredMixin`).
- `rescue/rules/layout/model.py`: drop `pages` from the rule set's layout format (D108).

**Tests.** Format round trip and refusal; `link` by id with an input, an element type and a missing id; `todos` for each kind; `for_stage` picks the matching template, else empty; loading the bundled file twice changes nothing and never touches an admin's row; the migration applies to a database with stages (`core/tests/test_audit_migrations.py` still passes).

## Step 2. The designer and the tile

**Adds.**
- `templates/rescue/stage.html`: the Judge screen tile next to Rules, shown when `rules.can_configure`, with the To do count (D106).
- `rescue/judge/designer_views.py`, `templates/rescue/judge/designer.html`, `static/js/judge/designer.js` (+ modules under 1,000 lines): page switcher Start / Scoring / Review and sign, device frame, the **live preview drawn by the same renderer as the judge pages** (step 3: build the renderer here first, in design mode), regions as buttons, the docked inspector (D34) with "Linked to" in two groups (D110), Add element with the four kinds (D111), control rules edited in place and saved to the rule set with "Shared by N stages" (D108), Not placed and Checks cards, Undo / Redo, Save (a presentation-only save: "Saved. No score changes."; a control rule change: the re-score dialog of `rescore.py` for every stage on the rule set), `⋯` → "Start again from a library template…", "Update available" when the template's hash differs (D109). A save conflict is refused like the graph editor's.
- `templates/rescue/stage_rules.html`: the warning strip with the same `todos` (D112).

**Tests.** View: save stores the layout; a control rule change goes to the rule set and makes a new rule version; a save over a newer one is refused; the To do count is the same on the tile, the Rules page and the designer. Browser: select a region, relink it, see the preview change; add a counter; Undo.

## Step 3. The judge's pages

**Adds.**
- `core/views/referee.py` and `templates/referee/matches.html`: My schedule tabs by role (D113). The Rescue runs tab reads the user's `RunPerson` seats in this tournament (published runs only for a judge who cannot edit the schedule, as the soccer list does); a person who is only a Rescue judge gets the page, not "not found". Keep the soccer part as it is; put the rescue reader in `rescue/judge/schedule.py`.
- `rescue/judge/views.py`, routes under `leagues/<abbrev>/rescue/stages/<pk>/runs/<run_pk>/judge/` (built beside the old pages, which step 5 then removed): `StartView`, `ScoringView`, `ReviewView`, and the JSON endpoints `PUT draft` (events by sequence number, idempotent, refused on a locked run), `POST preview` (the server's score and breakdown, nothing stored), `POST submit`, `POST no-show`. Who may: the seated judge and result staff, as `JudgeRunViewBase.has_required_role` (`rescue/judging_views.py:49`); reuse it, then delete the old class in step 5.
- Templates `templates/rescue/judge/{start,scoring,review}.html`, `static/css/rescue-judge.css`, `static/js/judge/` (`renderer.js` shared with the designer, `events.js` (event log, Undo, History, `sessionStorage`, the sync pill, D117), `map_line.js`, `map_maze.js`, `clock.js`, `signature_pad.js`).
- **Start (C.2, D28, D37, D114):** team name, team photo, robot photo (`inspection.Photo`), inspection status (`rescue/inspection_gate.py`); That's correct / Not correct (blocks, no override; the server refuses Advance); Start clock with its confirm; No show at any time, after a confirm, time = the Time input's limit, score 0, locked (`run_writes.set_no_show` changes to store the limit); Advance sets `running` and the graph's Showed up input where it has one.
- **Scoring (C.3, D8, D18, D19, D20, D57):** the map from the stage's judge screen and the map's route: one chip per passage direction (`rescue/judge/rows.py` rows), the panel's elements, *Checkpoint reached* with its rules applied through `controls.py`, Start clock if not running, Undo naming the change, End of game, Tick everything (`perfect_inputs`, D59), Review and sign.
- **Review (C.4, D13, D21, D115):** what was scored in the screen's order with Edit in place (time as mm:ss, capped), "corrected in review" in the log; the server's number and breakdown; the judge's signature, then the captain's full-screen step (Agree / Do not agree, no default; a comment required on Do not agree; signature pad with a typed-name fallback; "Captain cannot sign" with a reason); corrections disabled while the captain's signature is there, with "Remove captain's signature" (confirm, logged); Submit → `signed` or `scored`, locked.
- `rescue/judge/log.py`: `clean()` keeps the browser's sections and drops `signatures`; a server-only section (`submitted`, `reopened`) is written by the views, never taken from browser input (spec, Data). `rescue/run_writes.py`: submit, no show with the limit, reopen, the `RunSignature` rows.
- **Reopen (D115):** "Reopen run" on the run page (`rescue/run_page.py`, `templates/rescue/run.html`) for the Rescue committee and hosts, a required reason, an activity entry (`core.activity`), both signatures cleared. *Disputed* pill on the Runs page and the run page.

**Tests.** Python: My schedule shows the tabs by role (judge only, referee only, both); the draft endpoint is idempotent and refused on a locked run; a blocked check refuses Advance; No show stores the limit and 0; submit with both signatures → `signed`, without the captain → `scored` with the reason; a correction after the captain signed is refused; a browser log carrying `submitted`, `reopened` or `signatures` does not change them; Do not agree without a comment is refused; reopen needs a reason, writes the activity entry and clears the signatures; the score of a Line and a Maze run through the new path equals `build_values` + `evaluate` on the same log. Browser: tap a chip in each direction and undo; Checkpoint reached No adds 1 lack of progress and Yes takes it back; the clock reaches the limit and No show becomes primary; draw both signatures and submit; a reload keeps the taps.

## Step 4. Polish against the prototypes

Walk both prototypes against the real pages at 1280 × 800, 800 × 1280 and 390 px (screenshots for the PR); fix layout, focus and wording. Run the `ui-ux-designer` agent on the judge pages and the designer once; apply what it finds that the spec does not contradict and list the rest in the PR.

## Step 5. Switch over

- The Runs page's Judge button (`templates/rescue/_run_actions.html`) and every other link open the new pages for Line and Maze runs; move the new routes to the old paths (`.../judge/`, `.../judge-maze/` redirect).
- Delete `rescue/judging_line.py`, `rescue/judging_maze.py`, `templates/rescue/judge_line.html`, `judge_maze.html`, `judge_no_map.html`, `static/js/rescue_judge_line.js`, `rescue_judge_maze.js`, the Line and Maze adapters in `rescue/rules/adapters/` and `binds` readers that only they used, and the tests that covered them. **Keep** the Simulation judge page (`judging_simulation.py`, `judge_simulation.html`, `rescue_judge_simulation.js`, D50) and what it needs from `judging_views.py` and `_judge_base.html`.
- Docs: `docs/DESIGN.md` (judge mode sizes, the sync pill), `docs/ARCHITECTURE.md` (`rescue/judge/`), `docs/GLOSSARY.md` (Judge screen, Template, Element, Control). Update this plan's status line.

**Tests.** The full local CI (`ci-local`) on the branch with main merged in, before the PR is marked ready.

## Pull request

Draft PR "feat(rescue): judge screens built per stage from the rule set" with `[Shape 32](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/32)` in the body, linked with `p9q shape 32 link`, and "see #296" and "see #297" without a keyword (both are closed). Merge Danger: the new migration `rescue/0004_judge_screens` (reversible: it only adds three tables), the No show time change, the deleted old judge pages, and that a merge deploys to Portainer at once.
