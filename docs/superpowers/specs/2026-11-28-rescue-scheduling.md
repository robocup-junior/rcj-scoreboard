# Rescue: rounds per stage, one Runs page with scheduling on the calendar

Date: 2026-11-28. Branch `feat/rescue-scheduling`, on main. Refs #233 (D-RES-12-2 decided:
per stage), #305, #296; see #297, #302, #525.

## Intent

A Rescue stage plans its own rounds (Main competition: 3 rounds of 12 min; Technical Challenge: 1
of 20 min). The stage's runs list and its schedule generator become one page: set up rounds →
generate → preview on the calendar → drag → save. The generator stops putting runs into Avoid
calendar items, outside the fields' hours, or over a team's other calendar items. Judges can be
seated while scheduling or later. Calendar run cards read "R2 · Line Followers", never "Run 123".

## Model

- `RescueRound.stage` (FK `core.Stage`, `related_name="rescue_rounds"`) replaces
  `RescueRound.tournament`; unique `(stage, name)`. The tournament is `stage.league.tournament`.
  `RescueRun.clean` requires the run's round to be of the run's stage.
- `RescuePublishedRound` keeps its `(stage, round)` shape; its round is now always a round of
  that stage (`save_published_rounds` only accepts rounds with runs in the stage). Publishing and
  ranking read rounds by id, so they need no change beyond the split.

## Migration (`rescue/0024_rounds_per_stage`)

One self-contained migration (easy to fold into the initial one when #579's reset lands): schema
change plus one RunPython. Its operations in order: `stage` added nullable, `tournament` made
nullable, the `(tournament, name)` constraint dropped; the RunPython; then `tournament` removed,
`stage` required, unique `(stage, name)`. The RunPython ends with `SET CONSTRAINTS ALL IMMEDIATE`
on Postgres, so the schema steps after it never meet "pending trigger events".

The RunPython (both ways, one `core.activity.migration_audit.summary` entry per tournament each
way):
   - forward: each tournament round goes to every stage that has a run in it or a published
     row for it. The first such stage (lowest pk) keeps the row; each other stage gets a copy
     (name, run length), and that stage's runs and published rows are repointed to the copy.
     **A round without runs** is copied to every Rescue run stage (Line, Maze, Simulation) of
     its tournament, so a tournament set up before the change keeps its rounds where the
     generator now looks for them; with no run stage at all it is deleted (nothing could use
     it). The audit note lists both.
   - backward: rounds of one tournament with the same name merge into the lowest pk; runs and
     published rows are repointed, the copies deleted, `tournament` filled from the stage. When
     the copies had different run lengths, the longest wins (a run never shrinks under a
     calendar item that it overlapped), and the note says so.

## Page flow: the stage's Runs page (`rescue:stage_runs`)

One page, top to bottom (cards, DESIGN.md):

1. **Rounds** card: the stage's rounds (name, run length, runs), "Add N rounds of M minutes"
   (named on from the last R-number), a run length per round, Delete while a round has no runs.
2. **Schedule** card with two tabs, Generate and Import CSV (the CSV format as today). Generate
   keeps the generator's distribution (teams × rounds × fields, scrambled or fixed map, small
   break, lunch); the run length now comes from each round, not a form field. The old rule
   "rounds must divide by the number of fields" (and the Days box it needed) goes: every selected
   field gets runs, the days follow from rounds / fields rounded up (the scenario run of
   2026-11-28 had 3 rounds on 4 fields). Optional judges: pick people holding the Rescue judge
   role; each field gets one of them in turn.
3. **Preview** (after Generate or Import, nothing written): the small calendar with the proposed
   runs dashed, every planned day side by side, the rescue field columns; drag a run to another
   time or field and the server's run move check (`rescue.calendar_moves.evaluate_run_move`)
   answers live, on the card and in the table below it (round, team, field, time, judge, checks;
   a judge can be changed there). Save writes the runs (and judge seats) as they are shown.
4. **Runs** list: the saved runs with the saved filter bar (round, field, status, team search),
   a "No judge" pill where nobody judges, a "Judge busy" pill when the judge is on another run
   then, and bulk actions on the ticked runs: Assign judge, Delete.

The old schedule URL (`rescue:stage_schedule`) is removed, not redirected: the to-do item and
every link point at the Runs page. The tournament-wide Rounds page (`rescue:rounds`), its delete
URL and its sport-overview square go; the to-do's "Rescue rounds" item is replaced by the stage's
"Schedule the runs" item, whose hint asks for rounds first.

A judge seated on a run opens that run's judge screen (Line, Maze, Simulation) and scores it,
as a match's referee enters its result; other pages stay closed to the Rescue judge role (a "My
runs" list is #296).

Saved runs follow today's publishing: a run is public with its stage (not a draft stage), as
before; no extra draft state.

## Generator and the calendar

`generate_schedule` keeps its distribution. It takes one run length per round and an optional
`fit(start, length, pairs) → start`: before a slot (one start time, one run per field) is placed,
`fit` moves it to the earliest time at or after the cursor where every field of the slot is open
for the league (`TournamentHours.placement`; a field with no hours at all is not clipped, as the
run move check does), no Avoid calendar item of the league or the whole tournament overlaps
(`labelled_events(…, AVOID)`, the reader auto-place uses), the fields are not held, and no team of
the slot is busy (`core.team_events.plan._busy`: matches, runs, calendar items incl. timed
inspections and interviews; the reader the interview planner and Add items use). Later slots
follow from the moved cursor. `rescue.schedule_fit.calendar_fit` builds `fit` from one read.

## Reused, shared

- The preview mechanics of the interview Schedule tab (#568): `mini_context` with several days,
  the proposed layer of `calendar_app.js`, and its page script, renamed from
  `interview_schedule.js` to `plan_preview.js` and made generic (slot location key `table`, the
  location groups to show from the page's data, the form marked `data-plan-form`). Interviews
  use the same file.
- The probe writes the proposed runs and seats inside a transaction, runs
  `evaluate_run_move` on each (so proposed runs clash with each other too), then rolls back, as
  the interview planner does with calendar items.
- Judge clashes: `evaluate_run_move`'s judge check (other runs, matches refereed, calendar item
  seats) for the preview and bulk assignment; the runs list marks overlapping runs of one judge.

## Calendar label

The run feed's `code` is the round name ("R2"; "Run" without a round); the card puts round and
team on one line ("R2 · Line Followers"), the title adds the field. The read-only and public
calendars already used the round. The iCal summary carries the round too.

## Builder's calls

- Round edits need `schedule.edit` on the stage's league (they are part of scheduling now).
- Judges at scheduling: one judge per field, in the order picked; changed per run in the preview.
- POST renders the preview (no session stash): reloading asks the browser to resend, which plans
  again. Save posts the shown rows back and re-checks them before writing.
