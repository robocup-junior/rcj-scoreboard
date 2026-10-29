# Tournament templates and setup wizard

Design note for #310. A new tournament starts from a template that fills in
the standard setup, and a setup wizard walks the host through the rest. The
host can change everything afterwards. This note extends the setup-catalog
design (`2026-10-14-tournament-setup-league-catalog-design.md`, on
`docs/spec-setup-catalog`; its Flow, Data model and Applying the template
sections stay the starting point) with the decisions of 2026-10-27 to
2026-10-29.

## Status of decisions

Decided (walkthrough follow-up, 2026-10-29):

- Each wizard step saves immediately, so setup is resumable.
- The standard soccer template defaults below are accepted.
- Only knockout slots are created at setup. Swiss slots appear once the
  teams are known.
- The wizard sets up tables, arenas and fields in bulk (#377) and each
  league's full stage plan (#378).
- The slot grid anchor is per league, but the wizard can set it for all
  leagues at once, to the same value (#388).
- Default slot length for new tournaments is 40 minutes (#388).
- Hosts can override everything the template or wizard sets.

**Still open** (suggested defaults are what the plan assumes until decided):

| Item | Question | Suggested default |
|---|---|---|
| D-SETUP-04-1 (#232) | Where templates come from | D: built-in RCJ standard first, copy from a previous tournament second |
| D-SETUP-04-2 (#232) | Where templates live | B: JSON files in the repo; the league catalog stays in Python |
| D-SETUP-01-2 (#307) | Which leagues are pre-ticked | A: all selectable now; C: pre-ticked per template |
| Codes (D-SETUP-02-x, #308/#232) | League codes | Template names catalog keys only, so the catalog stays independent of the code list (league codes themselves never change) |
| Rescue template values | Document deadline offset, rounds, ranking, Simulation values (D-SETUP-06-1) | Ship as `null` (model defaults) until the rescue committee confirms: deadline 21 days before start, 8 rounds, best 7 at 60/20/20 |

## What a template holds

Tournament-level and per-sport defaults, as data:

- which catalog leagues are pre-ticked;
- daily playing hours and the fixed event blocks;
- soccer: slot length, grid anchor, referees per match, table batches by
  table type, the "Soccer playing times" availability profile name, and the
  default stage plan;
- rescue: field name prefix, rounds, document deadline offset (all `null`
  until confirmed, see above).

### Standard soccer template (accepted)

| Setting | Value |
|---|---|
| Playing hours | 09:00 to 18:00 each day |
| Opening ceremony | Day 1, 09:00 to 09:45, blocked; the grid restarts after it |
| Lunch | 12:00 to 13:00, every day; a soft window |
| Awards ceremony | Last day, 15:30 to 16:30, blocked; the grid keeps its rhythm |
| Slot length | 40 minutes |
| Referees per match | 1 |
| Default stage plan | Swiss (auto rounds) then Finals (page playoff, top 3 qualify) |

The all-of-RoboCup group photo is not in the standard template (internationals
only); hosts add it. To be confirmed by the soccer committee.

### Where templates live (D-SETUP-04-2 = B, suggested)

JSON files in the repo, one per template and version
(`core/setup_templates/rcj-standard.json`), read by a strict loader. No new
database model. Published versions are never edited in place; changes become
`@2`. The tournament records which one it used.

```json
{
  "key": "rcj-standard", "version": 1, "label": "RoboCupJunior standard",
  "leagues": {"preticked": ["soccer_infrared", "soccer_vision", "..."]},
  "days": {
    "hours": ["09:00", "18:00"],
    "blocks": [
      {"name": "Opening ceremony", "day": "first", "start": "09:00",
       "end": "09:45", "kind": "blocked", "grid_after": "restart"},
      {"name": "Lunch", "day": "each", "start": "12:00", "end": "13:00",
       "kind": "lunch"},
      {"name": "Awards ceremony", "day": "last", "start": "15:30",
       "end": "16:30", "kind": "blocked", "grid_after": "keep"}
    ]
  },
  "soccer": {
    "slot_minutes": 40, "grid_anchor": null, "referees_per_match": 1,
    "tables": [{"table_type": "2v2", "prefix": "Table"},
               {"table_type": "1v1", "prefix": "Table"}],
    "profile_name": "Soccer playing times",
    "stage_plan": [
      {"name": "Swiss", "type": "swiss", "rounds": "auto"},
      {"name": "Finals", "type": "single_elim", "format": "page_playoff",
       "qualifiers": 3, "third_place_match": false}
    ]
  },
  "rescue": {"fields_prefix": "Field", "rounds": null,
             "document_deadline_days_before_start": null}
}
```

- `day` is `first`, `last`, `each` or a 1-based number, resolved against the
  tournament dates.
- `"rounds": "auto"` means the Swiss round count suggested for the number of
  teams; until teams are known the host types a number.
- The loader uses frozen dataclasses and rejects unknown keys, unknown
  catalog keys, bad times and invalid kinds. `version` is required. There is
  no `jsonschema` dependency. Moving to database rows later (D-SETUP-04-2 = C)
  changes the loader, not the format.
- The format is kept compatible with D-RDOC-01-2 (rubric and document
  templates), which are out of scope here.

## Data model

- `Tournament.setup_template`, a short string such as `rcj-standard@1` or
  `copy:<source slug>`; empty for tournaments created before this. Steps read
  it to pre-fill; the review page and Activity show it. It is audited through
  the existing `Tournament` registration.
- Grid anchor: `ScheduleTemplate.grid_anchor` and
  `LeagueScheduleOverrides.grid_anchor`, both nullable times (null on the
  template means the day's first playing time, null on the override means
  inherit), mirroring how the slot length inherits. They belong to the #388
  grid work; the wizard adds them only if that work has not.
- Reused as they are: `League.catalog_key`, the league and tournament daily
  hours, `Field.table_type` and availability profiles (#377), `EventBlock`
  (#388/#370), `SoccerStageConfig` (seed source and qualifier count),
  `knockout_format` (#373), and the rescue round and field models.
- Wizard progress is not stored. A step's status (done, skipped, to do) comes
  from the same to-do engine that drives the dashboard (#386), so the stepper
  and the dashboard cannot disagree.

## The wizard

Every step writes immediately, can be skipped, can be revisited, and calls
the same services as the standalone pages. The host can change anything later
there. This matches "you already get a lot of stuff filled out, and you can
edit it" (2026-10-13).

| # | Step | What it does |
|---|---|---|
| 1 | Details | Today's create form plus "Start from" and daily hours. On save, applies tournament-level defaults and goes to step 2. |
| 2 | Leagues and sport defaults | Catalog leagues, pre-ticked per the template. Soccer: one slot length and one grid start for all leagues. Rescue defaults. |
| 3 | Event days | Playing hours and event blocks per day with weekday names, plus a read-only week preview (#370). |
| 4 | Venue | Soccer tables in numbered batches with table type and league sharing; the shared playing-times profile; rescue arenas or fields and rounds. |
| 5 | Stage plans | Each league's whole plan, for example Swiss, 3 rounds, then Finals (page playoff, top 3). |
| 6 | People | Links with counts: Users & roles (#345, D-AUTH-03-1 = C), referee join link and import, team import. |
| 7 | Review | What was created, with an edit link each. Finish goes to the dashboard, which shows "Continue setup" while to-dos remain. |

### Behaviour per step

**Idempotent.** Re-saving a step never duplicates rows: leagues are matched by
catalog key, then code, then name; event blocks are edited in place; table
numbering continues from the highest existing number; leagues that already
have stages are shown read-only with an "Edit on the league page" link.

**Leagues step, shared grid start.** One value is written to the template
anchor. A league with its own anchor or slot length is listed with an opt-in
checkbox ("Use the shared start for SIR, now 10:00"), unticked by default, so
an earlier host choice is never silently overwritten.

**Event days.** One row per day with weekday and date. Lunch is a soft window
and is not subtracted from playing times; blocked periods are. A third kind,
"info", only labels the timeline (a note, nothing is blocked or subtracted). Each block has
a "grid after" choice (restart, keep rhythm, custom start) and an optional
league scope; global is the default.

**Venue.** Several batches on one page (for example 4 x 2v2 and 6 x 1v1),
leagues pre-ticked by catalog table type (2v2: Infrared and Vision; 1v1:
both Entry leagues). One preview lists all batches numbered on (Table 1 to 4,
then Table 5 to 10) with editable names and clashes flagged; a clash blocks
the save. The "Soccer playing times" profile is built from the hours minus
blocked periods and linked to every new table. Rescue takes a field count and
prefix and a round count through the same numbering service. This half is
kept small and behind its own service because the rescue field and round
models may change (D-RES-03-1, D-RES-12-2).

**Stage plans.** Per soccer league, rows of stage type, rounds or bracket
size, knockout format, and "top N from the previous stage", pre-filled from
the template. "Suggest from expected teams [n]" fills the rows; the number is
used only to size the suggestion and is not stored. Later stages link to
their source stage. Knockout slots are created ahead of time as Match rows
with empty teams, "pairing pending" (#378, D-PLAN-1). Swiss slots are not
created at setup; they appear when round 1 is generated. An inconsistent plan
(for example top 5 into a 4-team bracket) is refused. Rescue leagues show
their automatically provisioned stages.

**Archived tournaments.** Step pages render read-only; writes are refused by
the normal archive lock.

### Rules for the implementation

- Steps only call services (catalog selection, table creation, the profile
  service, event blocks, stage plan creation, rescue field and round
  creation). A step must not re-implement a standalone page, or the two drift.
- Each POST runs under the tournament lock in one transaction and saves rows
  one at a time so audit logging stays complete.
- All routes are host-only (tournament settings, plus the capability of the
  area written).

## Copy from a previous tournament (second half of D-SETUP-04-1 = D)

A service copies a source tournament's setup into a new one in one
transaction, with remapped references. The source can be any tournament the
user hosts or administers, including archived ones (read only).

Copied: leagues (with catalog key, scoring, daily-hour overrides), schedule
settings and league overrides, stages and stage configs (seed links
remapped), tables and their leagues, availability profiles and windows, event
blocks, inspection profiles and amended items, rescue rounds and fields,
document configuration (deadline shifted by the same offset from the start
date) and ranking configuration. Dates map by day index (source day k to
target day k); days beyond the target's length are dropped and reported.

Never copied: teams, contacts, referees, volunteers, staff, matches, runs,
maps, submissions, or anything personal. Rescue maps are not copied (they
belong to a year's field layout; a separate "save maps as" covers reuse).

## Split-out issues

| ID | Content | Depends on | Size |
|---|---|---|---|
| W1 | Template loader, `rcj-standard.json`, `setup_template` migration, "Start from" and daily hours on the create form, tournament-level defaults, audit entry | #221 stack rebased onto collected, catalog keys (#379), slot default (#388) | small |
| W2 | Wizard shell, stepper, overview, leagues and sport defaults step, redirect after create | W1, to-do engine (#386), grid anchor fields | medium |
| W3 | Event days step with block rows and week preview | W2, `EventBlock` (#388/#370) | medium |
| W4 | Venue step: multi-batch tables with one preview, profile from hours minus blocked periods, rescue fields and rounds | W3, #377 | medium |
| W5 | Stage plans step: plan editor, suggestions, planned knockout slots, page playoff | W2, #378, #373 | large; needs careful stage-plan semantics (qualifier counts against bracket sizes, seed links, interplay with Advance filling slots) |
| W6 | People, review, Finish, "Continue setup", browser smoke test | W2 to W5, #342 | small |
| W7 | Copy from previous tournament | W1 and every copied model | large; remapping, date shifting, never-copy list |

Order: W1, then W2, W3, W4; W5 can start after W2 and run alongside W3 and
W4; then W6; W7 last.

## Risks

- The #221 onboarding work (#339 to #342) targets `main` and must be rebased
  onto the collected branch before W1; its migrations need renumbering.
- Open decisions on codes and pre-ticking are isolated: the template names
  catalog keys only.
- Stepper and dashboard disagreeing, avoided by one to-do engine.
- The anchor shortcut overwriting a league's choice, avoided by per-league
  opt-in.
- Template content drifting from the rules each year, avoided by versioned,
  immutable files recorded on the tournament.
- Copying is the riskiest part (remapping, dates, personal data), so it comes
  last, with an explicit never-copy list and tests for it.
