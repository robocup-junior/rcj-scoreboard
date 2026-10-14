# Soccer dropouts in Swiss stages, and scheduling without auto-place

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-SOC-01-1, D-SOC-01-2, D-SOC-03-1, D-SOC-03-2, D-AUTH-08-1); issue drafts SOC-01, SOC-02, SOC-03, SOC-04, SOC-05, SOC-06, AUTH-08
**Related specs:** [`2026-04-21-swiss-fixture-generator-design.md`](2026-04-21-swiss-fixture-generator-design.md), [`2026-04-28-swiss-next-round-ui-design.md`](2026-04-28-swiss-next-round-ui-design.md), [`2026-04-22-auto-placement-design.md`](2026-04-22-auto-placement-design.md), [`2026-04-25-autoplace-schedule-ui-design.md`](2026-04-25-autoplace-schedule-ui-design.md), [`2026-07-02-manual-referee-assignment-design.md`](2026-07-02-manual-referee-assignment-design.md), [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) (§5.1 withdrawal, §5.2 match states, §9 auto-placement), [`2026-04-20-standings-computation-design.md`](2026-04-20-standings-computation-design.md) (§7 withdrawn teams)
**Depends on / blocks:** depends on [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; the AUTH-01 "Forbidden" that ended the soccer test; D-ACCESS-05-1 on who may generate schedules). Coordinates with [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; setup checklist's Referees step), [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; where "Teams & fixtures" sits on the league page) and [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`; referees from volunteers). Blocks nothing.

> **The soccer test was cut short.** At 1:33:13–1:34:00 adding a field and then a
> referee returned "Forbidden" (AUTH-01, handled in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)).
> The meeting covered only league → teams → Swiss stage → round 1. Auto-place,
> result entry, the next Swiss round, Withdraw with an open match and standings
> with results were **not** exercised. Everything this spec says about those
> steps comes from reading the code on `origin/main` 727d055, not from the
> meeting. A soccer re-test is part of the implementation plan.

## Summary

Once a Swiss stage has generated round 1, its participant list is frozen.
Soccer needs to drop teams that don't show up or that leave mid-tournament. The
code has a Withdraw button, bye rotation and a whole-stage Unfreeze, but nothing
handles the dropped team's open match, and there is no "no-show" state that
keeps a team in the pairing. The meeting also found that a host can't give a
match a time and a field without the full auto-place setup (fields with
availability **and** referees). Four smaller findings need no decision: the
"Teams & fixtures" page never lists fixtures, the first stage starts empty, the
Progress and Standings pages are empty with no next step, and the stage name
clashes with the Swiss round labels. AUTH-08 (the referee form) is included
because its one decision is soccer's.

This spec settles: how a dropout is handled in later rounds and in the current
round, whether matches need referees before they can be scheduled, how a host
sets a kickoff and field by hand, and whether the referee "seniority" field
stays. It also gives the ready-now designs for SOC-02, SOC-04, SOC-05, SOC-06
and the undecided parts of SOC-01 and AUTH-08.

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-SOC-01-1 | When a team drops out mid-Swiss, how is it handled in later rounds? | A) stays in the pairing as a no-show, opponents get forfeit wins · B) removed, byes cover the odd count (today) · C) one bye, then no-show | C/A: "gets at least one bye … then … no-show" (1:32:11); "always leads to a lot of discussion" | Build A as a second action next to today's Withdraw (B), so C can be done by hand; soccer picks the documented rule | soccer | SOC-01 (no-show state, PR 7) |
| D-SOC-01-2 | What happens to the dropped team's already-generated match in the current round? | A) opponent gets a forfeit win (`withdrawn_forfeit`) · B) the two orphaned opponents play each other · C) cancel, no points | B asked but not answered (1:31:34) | A, with C offered on the same confirm page (the original §5.1 design) | soccer | SOC-01 (withdraw pipeline, PR 6) |
| D-SOC-03-1 | Must every soccer match have a referee before it can be scheduled? | A) yes (today) · B) per-tournament setting · C) host chooses at auto-place | none (1:33:24) | B: "Referees per match" (0–3, default 1) on the schedule settings | soccer + maintainers | SOC-03 (PR 8), setup checklist |
| D-SOC-03-2 | Can a host set a match's kickoff and field by hand when auto-place can't run? | A) yes, on the match page · B) only through #42 / #151 · C) no, auto-place only | none | A, built like the manual referee assignment (soft warnings) | maintainers (with soccer) | SOC-03 (PR 9), base for #42 |
| D-AUTH-08-1 | Keep the referee "seniority" ordering field? | A) drop · B) keep, relabel · C) keep for soccer leagues only | "in the end it doesn't matter" (1:00:46) | B, relabelled honestly as a priority that auto-place also uses | soccer | AUTH-08 (position field, PR 5b) |

### D-SOC-01-1: When a team drops out mid-Swiss, how is it handled in later rounds?

**Context.** Generating round 1 froze the list ("'This will freeze the
participant list.' Yeah, that makes sense. Although we still need to be able to
remove teams if it comes to it … there was some procedure we had for dealing
with no-shows that involves no longer scheduling people to play against them at
some point", 1:30:46–1:31:15; "we definitely need that feature", 1:31:24).
Christian described the rule: "At the beginning of the tournament, we would just
generate a Swiss round with the set of remaining teams. And if it happens during
gameplay, usually the eliminated team gets at least one bye. After that we
basically treat it as a no-show, which always leads to a lot of discussion. But
otherwise it wouldn't be fair to give the bye game to the same team each time"
(1:31:42–1:32:36). The raw Whisper text is less clear ("gets at least one buy.
then we … deal it after that as a no-to"). The first speaker's memory ("no
longer scheduling people to play against them at some point") and Christian's
description don't obviously agree on the order, so **the rule needs confirming
with Christian** (who offered
to explain how CatiGoal does it, 1:31:18). `docs/catigoal.md` and the CatiGoal
ingest spec don't describe CatiGoal's no-show handling.

**What the code does today** (`origin/main` 727d055):

- Withdraw only flips `StageEntry.status` to `withdrawn`
  (`core/views/stage_entry.py:212-246`). Nothing touches matches.
- The next Swiss round pairs `ACTIVE` entries only
  (`soccer/fixtures/swiss.py:33`, `:93-113`). With an odd count, the bye goes to
  the lowest-ranked active team without a prior bye
  (`soccer/fixtures/swiss.py:206-211`). Byes never repeat (master spec §3 and §7:
  "At most one bye per team per Swiss series").
- When every active team has had a bye, generation stops: "all remaining active
  teams have already received a bye; host must intervene"
  (`soccer/fixtures/swiss.py:42-48`, mirrored at `soccer/views/swiss.py:145-152`).
  With realistic league sizes this only happens after several dropouts in a
  small league, but then there's no way forward except ending the stage.
- `StageEntry.Status` has no no-show value: active / withdrawn / advanced /
  eliminated (`core/models.py:442-447`).
- A free win is not worth the same in both paths. A bye scores
  `points_win` and `bye_home_goals` (default 10:0;
  `soccer/models/match.py:228-234`). A `withdrawn_forfeit` scores `points_win`
  with goals fixed at 0:0 (`soccer/models/match.py:340-345`). Goal difference is
  a tiebreaker, so A and B rank teams differently.

**Worked example.** 8 teams, 6 Swiss rounds, team H leaves after round 2.

| | A) no-show | B) removed (today) | C) literal reading |
|---|---|---|---|
| Rounds 3–6 | 8 teams paired; H's opponent each round gets a forfeit win (3 pts, 0:0). No-rematch means 4 different teams get one. | 7 teams; one bye per round (3 pts, 10:0) to the lowest-ranked team without one. 4 different teams get one. | Round 3 as B (one bye), rounds 4–6 as A. |
| Odd starting count (e.g. 9 teams) | Every round has a bye **and** a no-show forfeit: two free wins per round. | Removing H makes the count even: no more byes. | Mixed. |
| Dead end | No bye dead end; H is an opponent until it has met everyone (the usual no-rematch limit still applies). | Possible once every active team has had a bye. | As A after the first round. |
| Who gets the free wins | H sinks to the bottom, so it is paired with low-ranked teams. | The bye goes to the lowest-ranked team. | Both. |

**Options.**

- **A) No-show stays in the pairing.**
  Data model: new `StageEntry.Status.NO_SHOW` (`"no_show"`). This needs a
  migration for the `core_stageentry_status_valid` check constraint. The
  generator pairs `ACTIVE` + `NO_SHOW`, never gives a no-show the bye, and never
  pairs two no-shows with each other. A match against a no-show is created
  already finished as `withdrawn_forfeit` (opponent `points_win`:0, goals 0:0,
  `reported_by` = the host who generated the round), just as byes are created
  already completed. So it doesn't block the next round and auto-place never
  gives it a field (auto-place only places `scheduled` matches,
  `soccer/scheduling.py:335-341`). Standings must include `NO_SHOW`
  (`soccer/standings.py:32-34`), and auto-seed must skip it (see "Also found"
  below).
  UI: a "Mark no-show" button next to Withdraw on the frozen entry list, plus a
  "no-show" pill in Teams & fixtures, Progress and Standings.
  Effort: M.
- **B) Removed, byes cover the odd count (today).**
  Data model: no change. The dead end stays unless soccer allows a second bye
  (for example "fewest byes first"), which changes the one-bye rule in master
  spec §3 and §7.
  Effort: none, or S for the second-bye rule.
- **C) One bye, then no-show.**
  Needs both A's state and B's behaviour, plus either a rule that switches
  automatically after one round or the host doing it by hand: Withdraw now,
  switch to "no-show" before the next round.
  Effort: M (as A) plus S for an automatic switch.

**Suggested default:** _(proposal, not decided)_ build **A as a second action
next to today's Withdraw (B)**. The host then picks per team, and C is a manual
sequence of the two. This keeps every reading of the transcript possible and
avoids building a rule nobody has confirmed. Soccer still has to say which one
the host documentation recommends, whether C's "one bye first" is a rule or a
habit, and whether a no-show forfeit should score like a bye (10:0) or stay 0:0.

**Outcome:** _pending_

### D-SOC-01-2: What happens to the dropped team's already-generated match in the current round?

**Context.** "So how do we deal with them? Do we just randomly give out two
byes? No, we play the two teams who don't have an opponent against each other,
right?" (1:31:27–1:31:40). Nobody answered.

**What the code does today.** The withdrawn team's `scheduled` match stays
scheduled. It blocks the next Swiss round ("round N has K unplayed match(es).
Finish (or cancel) them first", `soccer/fixtures/swiss.py:164-177`) until a host
opens it and enters a forfeit or cancels it by hand. The status meant for this,
`withdrawn_forfeit`, exists (`soccer/models/match.py:22`) but **no code sets
it**: the result form removes it from the choices (`soccer/forms.py:50`), and a
grep finds no other writer. The master spec describes the missing pipeline
("Scheduled matches involving a withdrawn team are converted to forfeits …
or cancelled per host choice", `2026-04-15-rcj-scoreboard-design.md` §5.1; and
"scheduled ──► withdrawn_forfeit (automatic: one team's StageEntry became
withdrawn)", §5.2). #14's acceptance criteria asked for it too, and #14 was closed
without it.

**Options.**

- **A) Opponent gets a forfeit win.** Withdraw becomes a confirm page that lists
  the team's open matches in this stage. On confirm, each one becomes
  `withdrawn_forfeit` (opponent `points_win`:0, goals 0:0, `reported_by` = the
  host) in the same transaction as the status change. This works for every
  stage type. In single elimination the opponent advances, because placeholder
  resolution already treats `withdrawn_forfeit` as a decided result
  (`soccer/fixtures/resolve.py:94`). Data model: none. Effort: S.
- **B) Pair the two orphaned opponents.** This only works when there are exactly
  two orphans in the round: two dropouts, or one orphan plus the bye recipient
  (whose bye is already a completed match and would have to be deleted). It
  needs match creation inside an existing round, a no-rematch check and a new
  slot on a field. In effect it's #151 (manual match creation) plus #42.
  Effort: M–L.
- **C) Cancel, no points.** Data model: none. Two side effects: cancelled
  matches don't count as played, so the same pair can be drawn again in a later
  round (`soccer/fixtures/swiss.py:145-150`), and `cancelled` is terminal and
  can't be reopened (`soccer/services/match_reopen.py:23`). Effort: S.

**Note.** If **no match of the current round has a result yet**, the cleanest
answer is to re-pair the whole round with the teams that are left. That's the
"Re-pair round N" action under "Ready now" (PR 4), which needs no decision. This
decision only matters once play in the round has started.

**Suggested default:** _(proposal, not decided)_ **A, with C offered as the
alternative on the same confirm page.** That's what the master spec and #14
already describe. It removes the hand-forfeiting that today blocks the next
round, and it works for round-robin and knockout stages too. B is left to #151.

**Outcome:** _pending_

### D-SOC-03-1: Must every soccer match have a referee before it can be scheduled?

![Progress after round 1: the match has no kickoff, no venue and no refs](../../design-review-2026-10/soccer-dropouts-manual-scheduling/soc-before-stage-progress.png)

**Context.** "What does 'Auto-plan schedule' do? 'Venue availability.' Right, we
do need a field to play on. Okay, fair enough" (1:33:00–1:33:13). "Because with
no venue and no referees… I mean, I guess I can add a referee" (1:33:24–1:33:35).
Then the "Forbidden" ended the test. Nobody said whether referees should be
optional.

**What the code does today.** Auto-place is the only way to give a match a time
and a field (apart from Django admin). It has two hard preconditions: "Venue
availability present" and "Referee availability present", meaning at least one
active, league-eligible referee with an availability window
(`soccer/views/autoplace.py:101-111`, `:196-215`). The scheduler then refuses to
place any match it can't give `n_referees_per_match` referees
(`INSUFFICIENT_REFEREES`, `soccer/scheduling.py:306-324`), and that number must
be ≥ 1 (`:403-405`). Both callers use the default of 1
(`soccer/views/autoplace.py:220`, `:249`; `soccer/views/advance.py:191`). The
setup checklist (a planned dashboard building block, defined in
[2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`))
has a Referees step. Unless that step is required exactly when auto-place needs
referees, the checklist and auto-place disagree. Referees can already be added by hand after placement
(`2026-07-02-manual-referee-assignment-design.md`).

**Options.**

- **A) Yes, as today.** No change. Small events and trial runs must create
  referees and windows first. The checklist should then mark Referees as
  required.
- **B) Per-tournament setting.** Add `referees_per_match` (0–3, default 1) to
  `ScheduleTemplate` (`soccer/models/schedule.py:37`), next to
  `autoplace_enabled` (`:57`), and edit it on the existing schedule settings page
  (`core/views/tournament.py:105`). Auto-place passes it through. With 0, the
  referee precondition becomes an info row ("Referees not assigned by
  auto-place"), and `_validate_inputs` accepts 0. Matches then show "No refs",
  and hosts can still assign referees by hand. As a side effect, 2 (main +
  assistant), which the scheduler already supports, becomes reachable from the
  UI. Migration: one field with a default. Effort: S.
- **C) Host chooses at auto-place time.** A "Referees per match" field on the
  auto-place confirm page. No migration. But each run can differ, the
  advance-stage flow (which auto-places without a form) needs its own answer,
  and the checklist can't know the answer in advance. Effort: S.

**Suggested default:** _(proposal, not decided)_ **B.** A tournament either rosters
referees or it doesn't. One setting keeps auto-place, the advance flow and the
setup checklist consistent, and it costs one field.

**Outcome:** _pending_

### D-SOC-03-2: Can a host set a match's kickoff and field by hand when auto-place can't run?

**Context.** There's no meeting quote on this. It follows from D-SOC-03-1: with
no field window or no referee, the host had no way to schedule the one generated
match (1:33:00–1:33:35).

**What the code does today.** The match page's result form has no
`scheduled_start` or `venue` (`soccer/forms.py`, `MatchResultForm.Meta.fields`;
`soccer/views/match_edit.py:98`). Only Django admin can set them
(`soccer/admin.py:120`). The master spec expected a basic form in Phase 1: it
lists "Day-of schedule-change UX *beyond the basic form*" as Phase 2 (§15.5), and §10.5
says manual edits of `scheduled_start`/`venue`/`referees` use the same
optimistic lock as result edits. #42 (quick-reschedule popover, batch shift,
conflict preview) is the Phase 2 work. #151 ("add ability to manually create
matches etc") has no body yet.

**Options.**

- **A) On the match page.** A host-only "Schedule" section on the editable match
  page with kickoff (in tournament time) and field, built like the manual
  referee assignment. Hard guards: the match is `scheduled`, isn't a bye, and
  the field belongs to the tournament. Soft warnings: outside every field
  window, the field is open to other leagues only, the field is busy, either
  team is busy. The write uses the match's `version` (optimistic lock). A new
  service, `soccer/scheduling_manual.py` or similar, holds the checks so that
  #42's popover can reuse them later.
  Data model: none. Effort: S–M.
- **B) Only through #42 / #151.** Nothing until those are designed and built.
  The SOC-03 gap stays open until then. Effort: L, and not scheduled.
- **C) Auto-place only.** No change. The host fixes the inputs (field windows,
  referees) and re-runs. This is the most predictable option, but it's what
  blocked the test.

**Suggested default:** _(proposal, not decided)_ **A.** It's small, it matches the
"basic form" the master spec already planned, and it reuses the pattern that
landed in July for referees (soft warnings instead of hard blocks). #42 then
builds its popover on the same service instead of starting from nothing.

**Outcome:** _pending_

### D-AUTH-08-1: Keep the referee "seniority" ordering field?

**Context.** "'Seniority ranking for display ordering. Ties allowed.' What? Do I
assign someone seven? Is higher better or worse?" (1:00:32). "I mean, in the end
it doesn't matter, right? Because we just hardcode some roles, and then you
assign the roles to the volunteers, and then the volunteers are automatically
added" (1:00:46). The second quote points at referees coming from volunteer
roles (AUTH-11, [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`); the federation proposal's
`VolunteerAssignment` is "ordered" too).

**What the code does today.** `Referee.position` (`soccer/models/referee.py:26-31`)
is optional, ≥ 1, help text "Seniority ranking for display ordering (ties
allowed)". Lower numbers come first. It's used:

- as the default ordering of every referee list (`soccer/models/referee.py:57`,
  `core/views/referee.py:51`, `soccer/admin.py:149`), including the manual
  assignment dropdown (`soccer/assignments.py:49-54`);
- **as auto-place's second tiebreak**: among eligible referees with equal
  workload, the one with the lower `position` is picked first and becomes
  **Main** referee (`soccer/scheduling.py:272-293`). So it isn't display-only;
- as a column in #43's planned CSV import.

The field isn't shown on any page other than the form and admin.

**Options.**

- **A) Drop it.** Migration removes the column. Ordering falls back to last
  name, first name. Auto-place's tiebreak becomes name order, so the Main
  referee pick changes in tied cases. #43 loses the column. Effort: S.
- **B) Keep it, relabel.** Label "Priority" (or "Display order"), help text
  "Optional. Lower numbers are listed first and, when workloads are equal,
  auto-place picks them first (and as main referee)." Migration: help text only.
  Effort: XS.
- **C) Keep it for soccer leagues only.** Referees are one tournament-wide model
  shared by both sports (the test's "Rescue Referee One" is a `Referee` row
  eligible for the rescue leagues). Hiding the field per sport means
  conditional form logic for little gain. Effort: S.

**Suggested default:** _(proposal, not decided)_ **B, with honest wording.** It's
the smallest change, loses no data, and keeps the one real behaviour (who gets
Main in a tie) visible instead of removing it silently. Revisit once referees
come from volunteer roles (AUTH-11).

**Outcome:** _pending_

## Already decided in the meeting

Not up for re-discussion in this PR:

- **At the start of the tournament, a dropout is handled by generating the
  Swiss round again with the teams that are left** (1:31:49). This makes
  "Re-pair round N" (PR 4) ready now.
- **Removing teams after the freeze is needed** ("we definitely need that
  feature", 1:31:24). The open part is only how (D-SOC-01-1/-2).
- **Keep the word "stage"** (14:14–14:26: "I think 'stage' makes sense"). SOC-06
  is only about the default name and the hint.
- **The "Copy all teams from league" button stays** ("this 'Copy all teams from
  league' button was nice. I enjoyed that", 1:30:38). SOC-04 adds automatic entry
  for the first stage, and the button stays for late additions.
- **Referee availability will come from people entering it themselves** ("this
  will be imported from people entering their availability themselves anyway",
  1:02:06). That's AUTH-11's job. AUTH-08 only makes the first window
  optional on the create form.

## Proposed design

This section assumes the suggested defaults. Where a part depends on a decision,
that's marked inline. "Host-only" below means today's `HostRequiredMixin`. Under
[2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) these actions become the `league.schedule.edit` capability
(host plus the league's or sport's admins; D-ACCESS-05-1).

### Withdrawing a team (SOC-01; D-SOC-01-2)

![Teams & fixtures after round 1: frozen banner, Withdraw per entry, no fixtures](../../design-review-2026-10/soccer-dropouts-manual-scheduling/soc-before-stage-entries.png)

Withdraw changes from a one-click POST to a confirm page,
`GET/POST …/stages/<pk>/entries/<eid>/withdraw/`, still host-only:

```
Withdraw Soccer IR Team 2 from "Swiss"?
  Open matches of this team in this stage:
    SIR#1:01  Soccer IR Team 1 vs Soccer IR Team 2   Sat 10:30 · Field 1
  ( ) Award the opponent a forfeit win (3 : 0 points, goals 0 : 0)   ← default (if D-SOC-01-2 = A)
  ( ) Cancel the match (no points; these two teams may be drawn again)
  [Withdraw team]  Cancel
```

- One transaction: lock the stage (`_lock_stage_for_write`), set the entry to
  `withdrawn`, convert every `scheduled` match of the team in this stage, write
  audit entries, then run downstream placeholder resolution (single
  elimination).
- When the team has no open match, the page is a plain confirm.
- When none of the current round's matches has a result yet, the page offers a
  third choice and makes it the default: **"Re-pair round N without this
  team"** (see the next section). That's the start-of-tournament case decided
  at 1:31:49.
- `withdrawn_forfeit` becomes **reopenable** by a host (add it to
  `REOPENABLE_STATUSES`, `soccer/services/match_reopen.py:23`), so a mistaken
  withdrawal can be undone: Reactivate the entry, reopen the match.
- The forfeited match keeps its time and field for the record. Auto-place
  still treats that slot as taken (`soccer/scheduling.py:209-212`). Freeing it
  is a small follow-up if hosts ask.

### Re-pairing the latest round (SOC-01, decided at 1:31:49; ready now)

Today the only way to regenerate is **Unfreeze**, which deletes every match and
round in the stage (`core/views/stage_entry.py:288-330`). The Swiss next-round
spec left "round-rollback UI" out of scope (`2026-04-28-swiss-next-round-ui-design.md` §2).

- New host action on Progress: **"Re-pair round N"**, shown for the latest round
  of a Swiss stage while none of its non-bye matches has a result (`completed` or
  `forfeited`). Auto-created rows (the bye, and no-show forfeits if
  D-SOC-01-1 = A) don't count as results.
- The confirm page lists the matches that will be deleted (including any times,
  fields and referees already placed) and the active teams that will be paired.
- POST runs in one transaction: delete round N's matches and its `StageRound`,
  then call `generate_swiss_round`. If generation fails, nothing changes.
- For round 1 this works the same and leaves the entries frozen. Unfreeze stays
  as the full reset.
- It works with today's Withdraw (which leaves the dropped team's match
  `scheduled`), so it doesn't wait for PR 6. Once PR 6 lands, `withdrawn_forfeit`
  rows don't count as results either, and the withdraw page links here.

### No-show state (SOC-01; only if D-SOC-01-1 = A, or C)

- `StageEntry.Status.NO_SHOW = "no_show"`, label "No-show". Migration updates
  `core_stageentry_status_valid`.
- Entry list on a frozen stage: **Withdraw** (removed from pairing) and
  **Mark no-show** (kept in pairing; each opponent gets a forfeit win). Both
  share the confirm page above for the current open match. "Reactivate" works
  from either state.
- `generate_swiss_round`: pair `ACTIVE` + `NO_SHOW`; `select_bye` skips no-shows;
  the DFS rejects a no-show vs no-show pair; matches with a no-show are created
  as `withdrawn_forfeit`. Round-robin and single elimination keep pairing
  `ACTIVE` only.
- Standings include `NO_SHOW` rows with a pill. Progress shows their forfeits
  with the status label "Forfeit (no-show)".
- Open for soccer, listed under D-SOC-01-1: whether a no-show forfeit scores
  10:0 like a bye.

### Also found while reading the code (not discussed in the meeting)

- **A withdrawn team can be seeded into the next stage.** Auto-seed takes the top
  N rows of `standings.compute(source)` (`soccer/services/auto_seed.py:100`,
  `:129`), and `compute` includes `withdrawn` entries
  (`soccer/standings.py:32-34`). A withdrawn team that's high in the table would
  be entered in the knockout as `active`. Proposal: auto-seed skips `withdrawn`
  (and `no_show`) rows and the cut moves down. Soccer should confirm. Effort: S,
  part of PR 6.
- The Progress page hides the "Generate next round" button when the round is
  blocked (`soccer/views/progress.py:111-116`). With the withdraw pipeline this
  happens less often. SOC-05's empty states add a line that says why.

### Scheduling without the full auto-place setup (SOC-03)

- **Referees per match** (if D-SOC-03-1 = B): a `ScheduleTemplate.referees_per_match`
  field (0–3, default 1) on the schedule settings page. Auto-place and the
  advance flow pass it. With 0, the "Referee availability present" row becomes
  info ("Referees are not assigned by auto-place; assign them on each match"),
  and the setup checklist's Referees step follows the same setting.
- **Field windows:** when "Venue availability present" fails, the row's fix-link
  offers "Fill availability from the time window". That action belongs to the
  tournament daily time window, a building block planned in
  [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`):
  `day_starts_at` / `day_ends_at` on the tournament (overridable per league),
  and an action that creates an availability window for each tournament day on
  every field (and referee) that has none yet. Until it exists, the fix-link
  keeps today's link to the venue list.
- **Manual kickoff and field** (if D-SOC-03-2 = A): a host-only "Schedule"
  section on the match page, above the Referees section:

```
── Schedule ─────────────────────────────────
 Kickoff  [ 2027-04-02 ] [ 10:30 ]   Field [ Field 1 ▾ ]   (Save)
 ⚠ Field 1 has no availability window at this time
 ⚠ Soccer IR Team 1 also plays SIR#1:03 at 10:40
```

  Saving writes `scheduled_start` and `venue` with the version check, flashes the
  warnings, and doesn't block. A "Clear" button unschedules the match so
  auto-place can place it again. Progress rows link "Set time" to this section
  for unplaced matches.

### Fixtures visible after generation (SOC-02; ready now)

![League page before teams were entered: "Teams & fixtures" is hidden under "More"](../../design-review-2026-10/soccer-dropouts-manual-scheduling/soc-before-league-sir-no-entries.png)

The match from "Generate fixtures" exists, but "Teams & fixtures" only lists
entries (`core/views/stage_entry.py:76-93`, `templates/stage_entry/list.html:75-173`).
The only output is the flash message. The matches are on Progress
(`templates/soccer/progress.html:44-91`), which the page doesn't link to. The
missing field isn't the cause.

- "Generate fixtures" redirects to **Progress**, as "Generate next round"
  already does (`soccer/views/fixtures.py:242` vs `soccer/views/swiss.py:221`).
- "Teams & fixtures" gets a **Fixtures** panel under the teams once matches
  exist: one compact list per round or group (code, teams, kickoff or "not
  placed yet"), built from the same `_sections` / `_row` helpers as Progress
  (`soccer/views/progress.py:50-84`), and a "Open Progress (N matches)" link.
- On Progress, a scheduled match with no kickoff, field and referees shows one
  cell, "Not placed yet: Auto-place schedule" (or "Set time" if D-SOC-03-2 = A),
  instead of three "No …" cells.
- On the league page, "Teams & fixtures" moves out of the "More" disclosure
  (`templates/league/detail.html:137-141`) at least while the stage has no
  fixtures. The "Pending fixtures" pill (`:98`) links to it. Keep this change
  small: the league page layout is redesigned in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).

### Teams entered automatically in the first stage (SOC-04; ready now)

`StageCreateView` creates no entries (`core/views/stage.py:62-79`). On the stage
form, when the league has no stage yet, show a pre-ticked checkbox **"Enter all
N teams from SIR"**. On save, run the same insert as `StageEntryBulkCopyView`
(`core/views/stage_entry.py:249-284`). Later stages keep today's behaviour
(seeded from the previous stage, or entered by hand). The copy button stays
until the stage is frozen. Format suggestions (a planned building block that
suggests stage formats from the team and field counts, with "Apply") must do the
same: "Apply" also enters the league's teams in the first suggested stage.

### Empty Progress and Standings (SOC-05; ready now)

![Progress right after creating the stage](../../design-review-2026-10/soccer-dropouts-manual-scheduling/soc-before-stage-progress-0of0.png)

- Progress with no matches hides "0 of 0 matches reported · 0 outstanding" and
  shows the stage's state and the next action, linked for hosts:
  "No teams entered → Add teams"; "N teams entered, fixtures not generated →
  Generate fixtures"; "Fixtures generated, none placed → Auto-place schedule".
  The view needs the entry count and frozen state in its context
  (`soccer/views/progress.py:86-116`).
- Progress with a blocked next round says why in one line ("Round 2 can't be
  generated yet: 1 match in round 1 has no result").
- Standings for a stage with no result explains that the table fills in once a
  match is recorded, and links to Progress or Teams & fixtures for hosts. Other
  viewers see the text without links (`templates/soccer/standings/_table.html:38`,
  `templates/soccer/standings/host.html:50-54`).

![Standings after round 1 was generated, before any result](../../design-review-2026-10/soccer-dropouts-manual-scheduling/soc-before-stage-standings.png)

Observation from the screenshot (not raised in the meeting): before any result,
Standings shows all-zero rows, one of them marked "tie broken by start number".
The empty-state text above can replace the table until the first result.

### Stage naming (SOC-06; ready now)

The test stage was named "Round 1" and given six Swiss rounds. Progress then
reads "Progress · Round 1", with a "Round 1" section inside (screenshots above).

- `StageCreateView` pre-fills the name from the chosen type ("Swiss",
  "Round robin", "Knockout") while the host hasn't typed one, and it stays
  editable. Today only "Generate next stage" pre-fills a name ("Finals",
  `core/views/stage.py:132-138`).
- The name field's help text: "A phase of the league, such as Swiss or
  Knockout. Its rounds are created inside it."
- Stages created by "Apply" in format suggestions get the same type-based
  names, so a multi-round Swiss stage is never named after a round.
- Suggestion (not discussed): "Generate fixtures" warns when `swiss_rounds` is
  above `max_rounds_for(active teams)` (`soccer/models/config.py:27-31`), with a
  fix-link to Edit stage. Today that check runs only when editing a stage that
  already has ≥ 2 entries (`core/forms/tournament.py:310-322`), so "6 rounds with
  2 teams" went through with no warning.

### Referee form (AUTH-08; partly ready now)

![Referee detail after creation: the availability window is a separate step](../../design-review-2026-10/soccer-dropouts-manual-scheduling/setup-before-referee-detail.png)

- Notes help text (ready now): "Internal notes for hosts. Don't enter ID or
  passport numbers, health or emergency-contact data." The current warning
  (`soccer/models/referee.py:32-41`) comes from the soccer referee spec (#17),
  not from the old CMS.
- Optional first availability window on the create form (ready now). It defaults
  to the whole event, or to the tournament daily time window once that
  building block exists ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)). Then a referee can be created in one
  step. Today the create view sends the host to the detail page to add a
  window separately (`core/views/referee.py:128-130`, `core/forms/referee.py:132`).
- `position`: as decided in D-AUTH-08-1.

## Implementation plan

The PRs are ordered so the ready-now work ships first. Sizes are S ≈ ½–1 day and
M ≈ 2–3 days. PR #215 (fix-links) and PR #231 (Venue → Field rename) touch the
same templates (`stage_entry/list.html`, autoplace, venue wording), so rebase
on whichever lands first.

| # | PR | Issues | Waits on | Size |
|---|---|---|---|---|
| 1 | Fixtures visible: redirect to Progress, Fixtures panel on Teams & fixtures, "not placed yet" cell, league-page link | SOC-02 | **ready now** (league-page link: keep minimal, see [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`)) | S |
| 2 | Empty states and next steps on Progress and Standings | SOC-05 | **ready now** | S |
| 3 | "Enter all N teams" on the first stage; stage name default and hint; Swiss rounds warning | SOC-04, SOC-06 | **ready now** | S |
| 4 | "Re-pair round N" for the latest Swiss round without results | SOC-01 (start-of-tournament case) | **ready now** (decided at 1:31:49) | S |
| 5a | Referee form: notes text, optional first availability window | AUTH-08 | **ready now** | S |
| 5b | Referee `position`: drop or relabel | AUTH-08 | D-AUTH-08-1 | XS–S |
| 6 | Withdraw confirm page and pipeline; `withdrawn_forfeit` reopenable; auto-seed skips withdrawn teams | SOC-01 | D-SOC-01-2 (auto-seed part: soccer to confirm) | S–M |
| 7 | No-show state in Swiss pairing, standings and progress | SOC-01 | D-SOC-01-1 (only if A or C); after PR 6 | M |
| 8 | Referees per match setting; checklist and auto-place agree; "fill from time window" fix-link | SOC-03 | D-SOC-03-1; the fix-link needs the daily time window building block (see [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md), `docs/spec-setup-catalog`) | S |
| 9 | Manual kickoff and field on the match page | SOC-03 | D-SOC-03-2 | S–M |
| 10 | Soccer re-test session: auto-place, results, next round, withdraw, standings | TRACK-SOC | AUTH-01 resolved (see [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md), `docs/spec-access-roles`: most likely another signed-in account; it adds a 403 page naming the account) | n/a |

Every code PR adds tests in the existing files: `soccer/tests/test_swiss*.py`,
`core/tests/test_stage_entry*.py`, `soccer/tests/test_progress_views.py`,
`soccer/tests/test_autoplace*.py`. The cases SOC-01 asks for: a withdrawal with
an open match, an odd count after a withdrawal, and a no-show over several
rounds, including the bye never going to a no-show.

## Out of scope / handled elsewhere

- **The "Forbidden" that ended the soccer test** (AUTH-01) and who may generate
  schedules (D-ACCESS-05-1): [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`). Closed #130 ("bug 403 on
  venue edit/creation") may be a regression to check; the access spec could not
  reproduce the 403 for a host.
- **Soccer SuperTeam** (SOC-07, D-RES-10-1/-2/-3) and run/match numbering for
  "Jump to" (D-RES-09-1): [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`). #41 (per-league
  match durations) is related.
- **Interviews** (SOC-08, #173, #152): [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
- **Soccer catalog codes** (SOC-10 → SETUP-02), the setup checklist, and the
  tournament daily time window with its "fill availability from time window"
  action:
  [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).
- **League page layout and "Teams & fixtures" placement** (NAV-03, NAV-07):
  [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- **The public "Progress" button on the soccer league page** (PUB-07) and how
  withdrawn or no-show teams appear publicly: [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).
- **Referees from volunteer roles** (AUTH-11) and referee CSV import (#43):
  [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`).
- **Existing issues, not designed here:** #151 (manual match creation; covers
  D-SOC-01-2 option B), #42 (day-of reschedule UX; builds on PR 9's service), #41
  (per-league durations), #14 (closed; its withdraw criterion is PR 6), #49 and #47
  (closed; Progress and Standings), #215 (open PR, fix-links), #231 (open PR,
  Venue → Field).
- **Not discussed:** adding a late team to a frozen stage, and dropouts in
  round-robin groups beyond what PR 6 does for every stage type.
