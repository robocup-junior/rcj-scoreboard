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

- **One new migration**, `rescue/0006_judge_screens`, depending on `rescue/0003_run_numbers` (renumber it if main gains a `rescue` migration before the merge). Every later model change of this PR is folded into it. Schema only (spec, Data).
- Source files at most 1,000 lines (`scripts/check_file_size.py`); new modules in their domain package (`docs/ARCHITECTURE.md`): `rescue/judge/` for the screen, the runtime and its views, `rescue/rules/library.py` next to the rule set library for templates.
- Filters and tables follow `docs/DESIGN.md` § Filters and tables. Judge pages use judge sizing (16 px text, 48 px targets, 56 px main controls) on the app's tokens.
- Tests: each rule once, at the lowest level that sees it (repo `AGENTS.md` § Tests). New routes go into `core/tests/access_matrix_declarations.py`, not a 403 test per role. Browser tests only for JS, focus and layout.
- The old Line and Maze judge pages keep working until step 5.

## Step 1. Models, templates, the stage's judge screen

**Adds.**
- `rescue/judge/models.py` (or `rescue/models.py` if the app keeps one models module; follow what `rescue/rules/models.py` does): `RescueJudgeScreen` (stage OneToOne, `layout` JSON, `template` FK null, `template_hash`, `updated_at`), `RescueJudgeScreenTemplate` (name, league type, year, variant, notes, layout, `source_hash`), `RunSignature` (run, role, name, image, `signed_at`, `agrees`, comment, `cannot_sign_reason`; unique per run and role; spec, Data: kept out of `judge_log` so lists, rankings and re-scores do not load images). Migration `rescue/0006_judge_screens`.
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

Draft PR "feat(rescue): judge screens built per stage from the rule set" with `[Shape 32](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/32)` in the body, linked with `p9q shape 32 link`, and "see #296" and "see #297" without a keyword (both are closed). Merge Danger: the new migration `rescue/0006_judge_screens` (reversible: it only adds three tables), the No show time change, the deleted old judge pages, and that a merge deploys to Portainer at once.

## Status at ac013c414

Handover for the next agent. Head `ac013c414781032c3d121dd0600a96e8764c10b9` on `feat/judge-screens`, draft PR [#762](https://github.com/robocup-junior/rcj-scoreboard/pull/762), main merged in at that commit. This plan's earlier text is the original slice plan: where it disagrees with the spec's Round 12 (D106 to D133) or with this section, the spec and this section win. Stale in the text above: the step 3 "Tick everything" and "History" (removed, D125), "one chip per passage direction" (map taps, D123), the 48/56 px sizes (D124: 44 px), "fold every later model change into the migration" (no model change after the first round; main's rule is now a new migration per change, never edit one on main), and "format version 1" (format 3 is current, v1 and v2 are read and upgraded).

### What is built, per step

- **Step 1 (models, templates, the stage's screen, `bundle`).** Done. `rescue/judge/{models,screen,bundle,upgrade}.py`, `rescue/rules/library.py`, one migration `rescue/0006_judge_screens` (three tables and a partial index). Judge screen format 3 (D130): blocks, groups, `flows`, `chips`, 12-column `layouts` per page and device (D118 to D121). Bundled templates for Line 2026, Line Entry and Maze carry their flows.
- **Step 2 (designer and tile).** Done. Screen, Blocks and Flow tabs; page and device switcher; Fit by width and height, with the phone fitted by width and scrolling (round 13); full-screen Try it; the designer restyled to the app's look. Library mode is the same designer (no stage, no links, no To dos, score actions read-only; the server refuses a template save that changes compiled score rules, D133). Tile name tags are a tab above the tile edge with the lock sign inside it (round 13).
- **Step 3 (judge pages).** Done. Start, Scoring, Review; renderer draws from the grid; map taps (D123); icon buttons for Checkpoint reached (D126); Redo next to a smaller Undo; ▶ clock button; the strip "Stretch N closed · Undo"; My schedule tabs; signing, reopen, withdrawn signatures. One shared parity fixture `rescue/tests/fixtures/judge_controls.json` for the Python and JS scorers.
- **Step 4 (polish).** Done through eight screenshot sets, `judge-screens-*` in release `pr-575-images`, last sets `-13-` and `-14-`.
- **Step 5 (switch over).** Done. The old Line and Maze judge pages, adapters and their tests are deleted (the PR body lists the tests made redundant, as AGENTS.md asks). Docs (`DESIGN.md`, `ARCHITECTURE.md`, `GLOSSARY.md`) were updated in earlier rounds.
- **Flow graph (D127 to D133).** The Flow tab replaces Conditions: a Run flow plus a flow per group; score actions compiled by `rescue/judge/flow_rules.py` into the rule set's `score_rules`; evaluated by `controls.py` (server) and `flow_eval.js` and `model.js` (browser); checks gate Save.

### Decisions of rounds 12 and 13

All are in the spec's Round 12 section: D118 to D133 (table), "Calls made for blocks, the grid and conditions" and "Calls made for the flow graph". The contract with every call is the ignored working note `.p9q/flow-contract.md` (`## Decisions`) in the worktree. Short list:

- **D108 (user, round 12): score rules are shared per rule set and keyed.** Identity is flow key + node id (+ the input for a stretch-list field). A save replaces that rule and writes through to sibling stages only the actions that changed; a delete removes the rule for all stages, with a confirm naming them. New score nodes get ids `s` + 6 random base36 characters. Server module `rescue/judge/flow_share.py`; late-joining stages adopt shared rules (`adopt_shared`); rule-count cap `score_rules.MAX_RULES` = 200 (`TooManyRules`); row locks in `lock_screens`.
- **Revert safety (round 12).** `flow_rules.mirror_when` also writes old-format `when` rules marked `"mirror": true` for add and set rules from a single answer on the control's own row. `controls.derive`, `scoring_part`, `version_hash`, `model.js` and `upgrade.py` skip them.
- **Maze (round 12).** The blue visits block `in_blue.visits` is linked by id to the rule input `in_blue`, field `visits`; the tile pop-up shows one stepper (`Flow.tileFields` hides only the row the block edits).
- **Templates on deploy.** No data step (one migration rule): the library page shows a "newer bundled templates" notice and a Load button (`library.newer_bundled_templates`).
- **Line templates.** Yes and No both advance the stretch; No also raises Lack of progress to at least 3 on Line 2026. Line Entry only advances. Every Line and Line Entry rule set gets a new rule version (listed in Merge Danger).
- **Wording.** "End of run", never "End of game"; no "module" or "game" in UI text.
- **Round 13 (Main).**
  - A sibling that **has** the action's group but cannot take the change (no matching block that is not a plain Yes/No, or a screen that would not read, or caps) **refuses the whole save**, atomically, with a sentence naming the stage and what it lacks; the preview shows it as a Must fix; template Apply and Update refuse the same way (their sentence has no "or remove the action"). A plain Yes/No block is copied; a block matches by id, else by kind, label and equal link (an unlinked block never matches a linked one).
  - A sibling that **lacks the group** (a group one stage added, random id) is **skipped**: the rule still applies rule-set-wide and that stage's designer shows the "Another stage on these rules adds N score actions" note. (Refusing it blocked every score action in a stage-added group; the Review stone found it.)
  - Sibling-save locking test: sequential (a stale save gets 409 "Someone saved after you opened it", nothing lost). A threaded version was dropped as timing-dependent.
  - Designer: tile name tab above the edge; phone Fit by width with vertical scroll (tablet Fit stays whole-frame; scroll position kept across edits).

### Known gaps

- **Must-have 12 of Shape 32 (Tick everything).** Removed from the judge page on the user's order (D125). The shape text still names it, so Proof stays `warn`. The user must reword the shape; do not re-add the button.
- **Revert loss.** A code revert keeps working for add and set rules from a single answer (the `when` mirrors). It stops applying raise-to-at-least-N, compound conditions, map or run facts, answers from another question and tile-scope rules. The rule set keeps `score_rules` and its new rule version. Undo is `warn` for this; the one table door (`rescue/0006`) reverts with `migrate rescue 0005`.
- **Main's failure.** `core/tests/test_access_matrix.py::test_every_route_is_classified` fails on main since `87bc3c97e` (the unnamed root route `/favicon.ico` is missing from GLOBAL). Not touched here; the PR body says so.

### Open minors and not-checked

From the last three rounds' reports (What, Review, Show me, Proof, Undo, Security):
- A score action in a stage-added group also scores other stages that have no block for it; their judges see no element, and only their designer gets a note (not the author's).
- Two equal-looking blocks (same kind, label, link) in a sibling make the match ambiguous: the first is taken.
- In the scrolled phone Fit view, "Score so far" sits flush against the left border of the run bar tile.
- Touch in the phone Fit preview: a finger scrolls, but resize and vertical moves there go through the keyboard or the inspector's number fields (a child cannot override the parent's `touch-action`).
- The tablet strip frame's map lines did not paint in headless WebKit (the phone frame shows them); the Try it frame shows page background under its lower part (judged a capture artifact).
- No test covers the designer's tile name tabs or the lock sign.
- The sibling-save lock itself (`flow_share.lock_screens`) has no test of its own; only the token path is tested. The re-score panel has no browser test. No browser parity case shows a mirror counted once. Mirror order after a revert is unexamined.
- Older minors: captain dialog focus; tournament copies lack custom element types; the `user_names` email fallback in the withdrawn-signatures list; text fields rebuilt per keystroke (`app.js`).
- The spec still names Tick everything at lines 744 and 750 (nit).
- Not driven live by Proof: No show, signing, Submit, map-tile taps, a two-stage designer edit. Show me did not retake the Maze pages or the library in rounds 13 and 14.
- Review did not trace a tournament where a stage is added after another stage's group exists.

### CI and stones

- **Impact gate on `ac013c414`, main merged in** (`/tmp/impact12.log`, `.ci-local/ac013c414-*`): lint, format, file size and `makemigrations --check` pass; browser 631 passed; pytest 12277 passed, 4 skipped, 1 failed (main's favicon test). It is the impact gate, not a full run: `rcj_scoreboard/urls.py` changed, so it selected every mapped test, but the nightly-only sweeps did not run. No full `ci-local` was run. The gate takes about 40 min; start it with `nohup ci-local --impact <worktree> > /tmp/impactN.log 2>&1 &`.
- **Stones for `ac013c414`** (all saved): What info https://prehistoriq.com/r/qp7nyuhh78; Review pass https://prehistoriq.com/r/c6kb7cb2y7; Show me pass https://prehistoriq.com/r/s8ujzhqx4k; Proof warn https://prehistoriq.com/r/2sq5v7dbnv; Undo warn https://prehistoriq.com/r/v9upkgkaer; Security pass https://prehistoriq.com/r/5g6yjpmerb. Combined writing pass: https://prehistoriq.com/robocup-junior/rcj-scoreboard/pull/762#t-baxfawtz3i.
- **PR body** (`.p9q/pr-762-body.md`, ignored; edit via `gh api -X PATCH repos/robocup-junior/rcj-scoreboard/pulls/762 -F body=@.p9q/pr-762-body.md`, `gh pr edit` fails) is current for this head: Merge Danger names `rescue/0006_judge_screens`, the impact-gate caveat and the Portainer deploy. If code changes, update the CI line, rerun the gate, and refresh the stones with `p9q fill what review showme proof undo security --repo robocup-junior/rcj-scoreboard --server 'https://prehistoriq.com'`, then the combined writing pass (`p9q writing save .p9q/writing-result.md --writing checked`).
- The PR is draft. Never mark it ready, never merge it.

### Demo stack

- Project `rcj-judge-screens`, web at http://localhost:8007 (mounts the worktree, so JS and CSS edits are live), mail on 1087. Log in through `/demo/accounts/` as user 2 with the cookie `noswitch=1`; open the browser tab and log in inside one eval cell (the tab closes between cells).
- Commands: `docker compose -p rcj-judge-screens -f compose.yml -f /home/stefan/robocup/demo/rcj-judge-screens.override.yml exec -T web python manage.py ...`.
- Data: the stage screens were reset and loaded from the bundled templates. Runs played by the stone agents remain (Line runs 43, 44, 47 were driven through No and Review; Proof added photos and a robot for Ramp Rats through a Django shell). Nothing from the demo is committed.

### Working notes

The ignored `.p9q/` directory in the worktree holds `blocks-contract.md`, `flow-contract.md`, `library-mode.md`, `pr-762-body.md`, `round12-msg.md` to `round14-msg.md` and the stone reports. Parked agents (`JudgeScreens.BlocksServer`, `FlowScore`, `FixRenderer`, `DesignerGrid`, `FlowRefactor`, `StoneWhat2` and the other stone agents) may be gone by the time you read this; the files are the source of truth.

## Round 14: the Review page's scoring zone (D134 to D137)

Added after "Status at ac013c414"; where the two disagree, this section wins. The commits are "feat(rescue): the Review page's scoring fits one tablet screen, signing is a section below" and the review fixes after it.

- **What changed.** The Review page is two zones (spec D134). The scoring zone is the grid of one device screen (`tiles.REVIEW_ROWS`: landscape 8, portrait 14, phone 28 and the phone may scroll) with the tiles *What was scored* (`f:rv_list`) and *Score and breakdown* (`f:rv_score`) and a sticky **Next: sign →**; signing is the section under the fold (`#rj-sign`, with **↑ Scoring** back), not a tile. `f:rv_sign` is gone from `tiles.FIXED`; `layouts.repair_review` (called by `screen.read`) drops it from a stored arrangement and replaces a device arrangement that held it, or reaches below the zone, with the default (a block tile placed there before goes too), so no stored screen needs a data step. The four bundled templates carry Review arrangements of 8 x 8 (list) and 4 x 8 (score) on landscape and score 12 x 4, list 12 x 10 on portrait (the largest list a tablet allows beside the score tile's least size).
- **The designer** draws the Review page with 8 rows, a dashed fold line under the grid and the signing section as a locked card below it (`renderer_review.js` `pageReview`, design branch). `designer_grid.js` `rows()` and `renderer.js` `gridHtml` read `bundle.tiles.grid.review_rows` for the Review page; the other pages keep `grid.rows`. A Check's `sel` is `tile:f:rv_list@<device>`: the grid switches to the Review page and that device, once per selection, and selects the tile.
- **The one-screen check** is `rescue/judge/review_fit.py`: it counts the rows the judge's list shows for each map of the stage (`bundle.review_facts`; no map: the template sample of 4 stretches and 10 map rows), sets the height they need in the columns the tile's width holds against the tile, for both tablets. A **Must fix** when the list tile is too short for the worst map though some legal shape would hold it, a **Note** when none would (so a big map never blocks Save). The pixel constants repeat the stylesheet's (`.rj-cols` 290 px columns, 32 px rows, 40 px header); `tests/browser/test_rescue_judge_review_zone.py` holds them together on the template sample (4 stretches, 10 gaps fits; 8 stretches, 20 gaps scrolls). If you change a row height or the column width in `rescue-judge.css`, change `review_fit.py` and run that test.
- **The judge page** (`settle()` in `renderer_review.js`): a list that does not fit its tile gets `is-tight`, then `is-scroll` with a scrollbar that stays and a "Scroll for more" hint (`data-more`); `renderer.js` keeps each tile's inner scroll position across a redraw. `--rj-top` (set by `settle`) makes the scoring zone end at the window's bottom edge so the sticky Next sits there.
- **Compact blocks everywhere** (D137): `renderer_blocks.js`, `renderer_ui.js` and `rescue-judge.css` (counters, yes/no icon buttons and checkboxes are one row; cards 8 px; list rows 36 px; groups of one block lose their heading). Touch targets stay 44 px (a secondary 40 px).
- **Open minors.** After a redraw at the foot of a scrolling list the "Scroll for more" hint comes back over about 25 px of the last rows (the restored `scrollTop` is applied after `settle()` sets `data-more`). The Check says "(1 stretches)" for a Line map with no checkpoint and "4 stretches" for a Maze template's sample. `TILE_PAD`, `CARD_PAD` and `HEAD` in `review_fit.py` were set by reading the CSS; only the landscape Line sample is measured. The sticky Next stays visible at the top of the screen while the signing section is scrolled into view (it is the foot of the scoring zone). A template save of a template whose league has no rule set skips the Review check. The designer's Review preview is drawn at tablet size only; the phone arrangement is not checked (a phone may scroll). Not driven live: a real tablet's browser chrome (the zone assumes about 130 px above and 60 px for Next in an 800 px window; with the staff banner of unpublished changes the Next button still fits at 1280 x 800).
- **CI and stones.** Last code commit `6864d35c6` (this section is a docs-only commit after it; the impact gate and the stones ran on `6864d35c6`): impact gate lint, format, file size and `makemigrations --check` pass, browser 635 passed, pytest 12282 passed, 4 skipped, 1 failed (main's favicon test). Stones: What https://prehistoriq.com/r/r87iawhymp, Review pass https://prehistoriq.com/r/67t2rp8s4i, Show me pass https://prehistoriq.com/r/h2sdnarxey, Proof warn https://prehistoriq.com/r/eg5ypjwp4c, Undo warn https://prehistoriq.com/r/5kugy6e2ff, Security pass https://prehistoriq.com/r/esxf9shha4. The list under "Stones for ac013c414" is out of date. The commits of this round: the feature commit, then review fixes 4b0a0858f, 638892230, 94741ffcd, fd0b68d0d, 6864d35c6. Screenshots: `judge-screens-14b-*` in release `pr-575-images`.
