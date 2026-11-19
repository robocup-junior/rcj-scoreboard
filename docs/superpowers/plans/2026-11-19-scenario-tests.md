# Scenario tests: whole-tournament playthroughs (draft)

Refs #556. Goal: a few tests that play a tournament through the real views (Django test client,
no browser), so that narrow view tests they cover can be deleted. Each scenario is one test
module with one shared world and several ordered steps; a failing step names the role and route.

## Cast

One user per role. Two of a kind only where a step needs the second one.

| Cast member | How it is made | Two? |
|---|---|---|
| Site admin | superuser (`admin_user`) | no |
| Host | `make_caller("host", t)` | no |
| Committee member | `make_caller("<sport>.committee", t)` | no |
| Reviewer | `make_caller("<sport>.reviewer", t)` | no |
| Inspector | `make_caller("<sport>.inspector", t)` | no |
| Judge | `make_caller("rescue.judge", t)` | no |
| Scorekeeper | `make_caller("soccer.scorekeeper", t)`; also the soccer interviewer | no |
| Interviewer A, B | per league; in soccer the scorekeeper role (A = the scorekeeper above, B = a second scorekeeper), in rescue the judge; staffed on the league's interview `TeamEvent` (`staff_users`) | yes: overlapping interviews, a staff member never double-booked |
| Referee A, B | `soccer.Referee` joined through `core:join_code` | yes: assignment across two fields, a conflict skips A and takes B, each sees only their own match |
| Team | mentor `TeamContact` from the team import, logged in by email | no |

Open question: `rescue.judge` holds no capability (`core/roles.py`), so a judge cannot score a
run; scoring needs `RESULTS_ENTER` (committee, host). The scenario asserts what the app does now
(judge gets 403, committee scores). If judges should score, that is a product change first.

## Scenarios

### S1. Soccer: setup to final ranking

1. Site admin creates the tournament (`core:tournament_create`, `rcj-standard`), grants the host.
2. Host picks leagues (`tournament:league_select`), adds two fields, imports 8 teams by CSV
   (mentor emails become team contacts), grants committee, scorekeeper, inspector.
3. Referees A and B join through the soccer join link; host adds a conflict A ↔ one team.
4. Committee builds the stage series (group stage of 8 → knockout of 4), generates fixtures,
   autoplaces with the referee planner. Assert: every match placed, no field or referee
   double-booked, A never on the conflicted team's match.
5. Committee publishes. Assert: public and team schedule show only published matches; welcome
   mail sent once.
6. Inspector records today's inspections, one team left out. Assert: that team's match is
   blocked, the others are not.
7. Results: scorekeeper through the grid, referee A through the referee app token on their own
   match (and 403 on B's match), one stale version gives 409. Scorekeeper cannot reopen; host
   can.
8. Standings, advance to the knockout (wizard), results, placeholders filled, final ranking
   published and public.

Replaces most of: `test_stage_fixtures_page`, `test_publishing`, `test_match_results_entry`,
`test_api_match_result`, `test_match_referee_views`, `test_standings_views`,
`test_progress_views`, `test_advance_stage`, `test_advance_wizard`, `test_team_import_views`
(happy paths only; edge-case tests of pure functions stay).

### S2. Rescue: setup to ranking

1. Host picks a Line league (stages provisioned), committee sets rounds, fields, maps.
2. Committee generates and executes the schedule (4 teams × 4 rounds × 2 fields).
3. Inspector passes the robots; one team missing gives the `warn` prompt on judging.
4. Judge opens a run: 403. Committee judges line runs, signs them; a signed run is locked
   for the committee, editable by the host.
5. Technical challenge scores, stage ranking, public ranking.

Replaces most of: `rescue/tests/test_views.py` (run/score paths), `test_judging_line`,
`test_inspection_gate`, `test_ranking`, `test_staff_role_access`.

### S3. Documents: hand-in to scores

1. Committee adds a required poster document with a deadline and a rubric.
2. Team signs in by email, answers, submits. Assert: handed in, version recorded; a second
   team submits after the deadline: late (or 409 when closed).
3. Committee assigns the reviewer (one conflict needs confirmation).
4. Reviewer scores and submits. Host without the reviewer role: 403 on review pages.
5. Team resubmits: the review reopens with kept scores. Reviewer submits again.
6. Document points show on the public ranking.

Replaces most of: `test_portal`, `test_documents_portal`, `test_documents_submissions`,
`test_documents_review`, `test_review`, `test_review_resubmit`, `test_review_assignment_status`.

### S4. Interviews and calendar

1. Host plans per-team interviews per league (`tournament:event_plan`): the soccer league's
   staffed by scorekeepers A and B, the rescue league's by the judge.
2. Put A on two overlapping interviews: `staff_event` warning, confirm; a referee on an
   interview overlapping their match: `staff_refereeing` warning.
3. Publish. Assert: teams see their slot on the portal schedule, each interviewer sees only
   their own interviews on My matches; an edit after publishing shows "changed" until
   republished.

Replaces most of: `test_team_events_views`, `test_team_events_publish`, `test_add_events_screen`.

### S5. Archive

On the finished S1 world: host archives. Every write in the scenario's route list answers 423,
reads still work, unarchive restores writes. Replaces `test_archive.py` happy paths; the
exhaustive `test_archive_lock.py` stays in the nightly sweeps.

## Sweeps with the same cast

The nightly sweeps (`test_access_matrix.py`, `test_archive_lock.py`, `test_reachability.py`)
loop over every role key per sport (about 23 callers). Cutting them to the cast above (plus
anon and a logged-in stranger) keeps one caller per kind and roughly halves the sweeps.

## Order of work

1. S1 and S3 first (the most narrow tests behind them), then delete what they cover.
2. S2, S4, S5.
3. Measure the gate after each step; stop deleting where a narrow test checks an edge the
   scenario does not reach.
