# Rescue competition model: rounds, fields, SuperTeam, stages and judging

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-RES-12-1, D-RES-12-2, D-RES-03-1, D-RES-03-2, D-RES-10-1, D-RES-10-2, D-RES-10-3, D-RES-13-2, D-RES-09-1, D-RES-02-1, D-RES-08-1); issue drafts RES-02, RES-03, RES-04, RES-06, RES-07, RES-08, RES-09, RES-10, RES-11, RES-12, RES-13, RES-14, SOC-07 (and SOC-09, merged into RES-13)
**Related specs:** [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md) (league-scoped judging), [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) (`LeagueScheduleOverrides`, §5.2), federation proposal on branch `docs/federation-proposal` (`docs/superpowers/specs/2026-10-08-federation-design.md`, replicated `Venue` / `StageEntry(team_gid)`)
**Depends on / blocks:** [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; who may judge, RES-01), [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; where rounds and fields sit in the nav), [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; `SIRST` catalog row, RES-05 ranking default), [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`; interviews and document review). Blocks NAV-03 and NAV-14 in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`), and SETUP-03's field count in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).

Code pointers are `path:line` on `origin/main` at 727d055 (the merge of PR #219).

## Summary

PR #219 ported the Rescue CMS into `rescue/`. In the walkthrough the pieces mostly worked, but the model behind them was hard to follow:

- Rescue has its own tournament-wide rounds and fields. They can only be reached from the global Rescue page, and the league page offers soccer "Venues" next to them.
- PR #231 renames `core.Venue` to `core.Field`, which would leave two models called "Field".
- SuperTeam was never built, in either sport, and the two sports describe it differently.
- The normalization group is a free-text box.
- Draft maps can be scheduled and judged.
- Runs have no number to jump to.
- Document review and interviews are not stages, and nobody has said whether they should be.

This spec puts those eleven questions in front of the people who decide them. It suggests a default for each, sketches the resulting design, and lists the bugs and polish that can ship today with no decision (RES-14, RES-04, RES-07, most of RES-06 and RES-11).

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-RES-12-2 | Rescue rounds and fields: tournament-wide or per league/stage? (also answers D-NAV-03-2) | A) tournament-wide, linked from every league and stage · B) per league · C) per stage | none on the model; "eight rounds in total" (19:23), "group that together" (33:57) | **A**, with an optional league restriction on fields through D-RES-03-1 | rescue + maintainers | RES-11, RES-12, RES-06, NAV-03, NAV-14 |
| D-RES-03-1 | One field model for Rescue and Soccer, or two? | A) fold `rescue.RescueField` into the core field model · B) keep both, hide core fields on rescue pages | none | **A**, after PR #231 merges; NAV-07 ships first either way | maintainers (with rescue) | RES-03, RES-11, SETUP-03 |
| D-RES-03-2 | Venue→Field: rename the DB tables, or only the UI? | A) full rename, as PR #231 does · B) UI labels and URLs only | B is "fine" (1:53:40); #231 does A | **A**: accept #231 as written | maintainers | RES-03, PR #231 |
| D-RES-10-1 | SuperTeam: a stage type in the sub-league, or a separate league? (also answers D-SOC-07-1, D-SETUP-01-3) | A) stage in both sports · B) league in both · C) stage for rescue, league for soccer | rescue: A (13:31); soccer: B today, A "in the end" (11:17–11:23) | **A as the target; C until soccer has per-stage durations** | all | RES-10, SOC-07, SETUP-01/02 (`SIRST` row) |
| D-RES-10-2 | How is a SuperTeam's composition modelled (both sports)? (also answers D-SOC-07-2) | A) new SuperTeam entity · B) generated `core.Team` row linked to its member teams · C) multi-team runs · D) not modelled, plain team | none | **B** | maintainers (with soccer + rescue) | RES-10, SOC-07 |
| D-RES-10-3 | How are SuperTeams paired? | A) automatic raffle (country + placement) · B) manual only · C) raffle the host can adjust | A (13:20); soccer "very similar" (12:30) | **C** | rescue (soccer to confirm) | RES-10, SOC-07 |
| D-RES-12-1 | Normalization group: derived or typed in? | A) derive and hide · B) free text, help text, required · C) derive with manual override | none ("pretty fucked", 19:42) | **C**, derived from the map (rescue to confirm the key) | rescue | RES-12, RES-06 |
| D-RES-08-1 | Draft maps: block or warn? | A) hard block · B) warn and confirm · C) block scheduling, warn when judging | A (48:40) | **A** | rescue | RES-08 |
| D-RES-09-1 | Numbering for "Jump to" | A) one integer sequence per tournament, both sports · B) one sequence per discipline · C) prefixed code per league | A (1:13:17) | **A** | soccer + rescue | RES-09, PR #212 follow-up |
| D-RES-02-1 | What should the Line/Maze judge screen be? | A) port the CMS tablet UI · B) extend the #219 table form · C) new design with referees | none | **no suggestion on the final shape; needs the rescue referees.** Interim: B's two missing pieces | rescue | RES-02 |
| D-RES-13-2 | Are document review and interviews stages, in both sports? (also answers D-SOC-09-1) | A) no (rescue: inside the Main competition; soccer: not scored) · B) judged stage type in both · C) soccer only · D) open rescue's document review to soccer | A for rescue (15:24); none for soccer | **A**, revisit when soccer asks for scored judged categories | soccer + rescue | RES-13, SOC-08 (input to #173) |

---

### D-RES-12-2: Should rescue rounds and fields stay tournament-wide, or become per league/stage?

This one blocks the most work: RES-11, RES-12, RES-06, and NAV-03/NAV-14 in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).

**Context.** David needed rounds and fields to schedule the RL Main competition. He found neither from the league or stage page. "Where do I get a round? Runs?" / "In the general one. … Top left." Then: "Okay, so that is inconsistent. I should be able to get to everything I need for the league from the league page there." / "That was the reason why we said we want to group that together." (33:45–33:57). What a round is: "Technically, a round is basically just the organizational side. We have eight rounds in total, and a run holds the information of which team is on which field with which map in which round." (19:23). "We built four different fields." (19:50).

Today:
- `RescueRound` and `RescueField` carry only `tournament` and `name` (`rescue/models.py:120-163`). The module docstring records this as a deliberate copy of the CMS (`rescue/models.py:3-12`). Maps are stage-scoped.
- The only links to them are on the global Rescue landing (`templates/rescue/landing.html:18,23`). The stage page shows bare counts, "1 tournament field(s)" and "2 tournament round(s)" (`templates/rescue/stage.html:60-61`).
- The generator and the run form offer *every* field and round in the tournament (`rescue/forms.py:741-749,842-847`), so Maze fields show up when scheduling Line.

| Today: stage page, counts with no links | Today: Rounds page (one name per submit) | Today: Fields page |
|---|---|---|
| ![RL Main competition stage page](../../design-review-2026-10/rescue-competition-model/res-before-stage-main-competition.png) | ![Rounds page](../../design-review-2026-10/rescue-competition-model/res-before-rounds.png) | ![Fields page](../../design-review-2026-10/rescue-competition-model/res-before-fields.png) |

**Options.**
- **A) Tournament-wide (today), linked from every rescue league and stage page.**
  - Data model: unchanged.
  - UI: a "Rounds & fields" card on the league page (the NAV-03 mockup from [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`), below), links on the stage page and the Schedule page, and bulk add (RES-11).
  - Migration: none.
  - Effort: S.
  - Fits "eight rounds in total" as organizational time slots. A league that plays fewer rounds just selects a subset in the generator, which it already can.
- **B) Per league.**
  - Data model: add `league` FK to `RescueRound`/`RescueField` and change the unique constraint to (league, name).
  - UI: each league has its own Rounds and Fields pages.
  - Migration: a round or field used by runs of several leagues has to be split into one row per league, and those runs repointed.
  - Effort: M.
  - Cost: five rescue leagues × eight rounds is 40 rows typed instead of 8. Shared physical fields (if any) get duplicated.
- **C) Per stage.**
  - Same shape as B but keyed on `Stage`. Same migration, more rows.
  - The only gain is a separate round set for a SuperTeam stage, which A already gives by selecting a subset (for example `ST1`, `ST2`).
  - Effort: M.

If D-RES-03-1 = A, fields inherit the core field model's optional `leagues` M2M ("Empty means any league", `core/models.py:411-415`). Under option A that gives a per-league restriction where it's wanted, without forcing it. Rounds stay tournament-wide.

![PROPOSAL (mockup): one RL league page with a Rounds & fields card, from the navigation-tree spec](../../design-review-2026-10/rescue-competition-model/nav-after-league-rescue.png)

*Mockup from [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; NAV-03). Its dashed note leaves exactly this decision open.*

**Suggested default:** A, with fields optionally restricted to leagues once D-RES-03-1 = A. Rounds are organizational time slots shared by the whole event. The complaint in the meeting was about reaching them, not about their scope. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-03-1: Should Rescue and Soccer share one field model?

**Context.** "But I have added a Rescue Line venue. I have no idea what a venue is." (35:24). David created "Rescue Line Field 1" under the league's **Venues** button, which rescue never reads. He was then told to "go back to the rescue section again, and you create the fields first" and created it a second time. Closing remark: "As long as it's a field when people are looking at which field to go to (or a stage, for OnStage), I think we're going to be good in that regard." (1:53:40).

Today there are two models:
- **`core.Venue`** (`core/models.py:397-437`): tournament FK, optional `leagues` M2M, and `name` and `short_name` that must contain a digit. Its pages sit under `leagues/<abbrev>/venues/` (`core/tournament_urls.py:69-109`), list only the venues linked to that league, and pin new venues to it (`core/views/venue.py:23-25`, `core/forms/venue.py:21-31`).
- **`rescue.RescueField`** (`rescue/models.py:143-163`): tournament and name only. `RescueRun.field` points at it (`rescue/models.py:235`, `PROTECT`). `import_cms` writes it with `update_or_create` (`rescue/management/commands/import_cms.py:440-448`).

The league page shows **Venues** for every league type (`templates/league/detail.html:31`). PR #231 renames `core.Venue` to `core.Field` and touches no `rescue/` file. After it merges, there will be `core.Field` and `rescue.RescueField`.

| Today: soccer "Venues" reachable from the RL league | Today: the rescue Fields page the runs actually use |
|---|---|
| ![Venues page on RL](../../design-review-2026-10/rescue-competition-model/res-before-venues-rl.png) | ![Rescue fields page](../../design-review-2026-10/rescue-competition-model/res-before-fields.png) |

**Options.**
- **A) Fold `RescueField` into the core field model.**
  - Data model: `RescueRun.field` becomes an FK to `core.Field`. A data migration creates one core row per `RescueField` and links it to the tournament's rescue leagues, so soccer pickers don't list it.
  - Data model: the digit rule on `name`/`short_name` has to be relaxed, or a short name generated, for imported CMS names.
  - Data model: a soccer "Field 1" and a rescue "Field 1" collide on `(tournament, name)` (`core/models.py:422-426`), so the migration must rename one.
  - Soccer auto-placement only uses fields with availability windows (`soccer/scheduling.py:195-207`). Rescue fields without windows are therefore never auto-placed for soccer.
  - UI: one "Fields" page per league. A per-league-type label shows "Stage" for OnStage. PR #209/#203 (multi-league from the UI) applies to rescue too.
  - Effort: L, after #231.
  - Gains: SETUP-03 counts one model; public "where do I go" pages ([2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`)) join one table; the open "interview rooms = fields?" question on #173 lands on one model.
- **B) Keep both and hide core fields on rescue pages.**
  - Data model: unchanged.
  - UI: NAV-07 hides **Venues** (or **Fields** after #231) on rescue leagues and points to rescue fields.
  - Effort: S.
  - Cost: two models with the same user-facing name, two field counts for SETUP-03, and two ways to restrict fields to leagues.

**Suggested default:** A, sequenced after PR #231. Ship NAV-07 (B's UI fix) first, because it is right under either option. One concept should mean one model: after #231, B leaves `core.Field` and `rescue.RescueField` side by side indefinitely. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-03-2: Should the Venue→Field rename change the database, or only the UI?

**Context.** The renaming sparked a disagreement about whether "field" breaks SQL or LLM-written code (32:35–32:42): "No, that does not mess up Postgres. It messes up Postgres if you use the name unescaped." Nobody stated a decision. At the end: "it's fine if it's called 'venue' in Postgres, right? As long as it's a field when people are looking" (1:53:40). Marek opened PR #231 during the call, and it renames everything.

**Options.**
- **A) Full rename, as PR #231 does.**
  - Models: `core.Field`, `soccer.FieldAvailability`, `Match.field`.
  - Migrations: `core/0024` and `soccer/0032` rename in place, with no row rewrites. URLs `/…/venues/` become `/…/fields/`.
  - The `GET /api/v1/soccer/match` response keeps a deprecated `venue` key for soccer-referee-app.
  - Verification in the PR: 2829 tests pass on SQLite and 2836 on Postgres 17, and forward/rollback was exercised on seeded data.
  - Effort: done, review only.
  - Django always quotes table and column names, so `field` as an identifier is not an SQL problem.
- **B) UI labels and URLs only.**
  - Rework #231 into a template/URL change, and keep `Venue` in code and the database.
  - Effort: S, but it throws away a verified PR. Code keeps a name that hosts never see, which is the mismatch this whole issue is about.

**Interaction:** if D-RES-03-1 = A, the merged model is `core.Field` (A) or `core.Venue` (B). Either works.

**Suggested default:** A. The work is written and verified on both databases. Leaving the code on "Venue" keeps the mismatch that confused people in the meeting. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-10-1: Is SuperTeam a stage type inside the sub-league, or a separate league?

This is decided once for both sports. It also answers D-SOC-07-1 and D-SETUP-01-3 (whether `SIRST` is a catalog row; see [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)).

**Context.**
- Soccer created `SIRST` as its own league: "Then we add another league for Soccer Infrared SuperTeam, as SIRST" (10:58). "The main idea is to have them in the same league in the end." / "Well, it gets a separate ranking table." (11:17–11:23).
- Rescue: "you generally want to have the same teams in it, right? So you would have to create the logic twice if you create a new sub-league for that." … "So I think it would make sense to have the type 'SuperTeam', and depending on which league it is, different stuff happens in the background." (13:31).
- The meeting asked whether the code "got buried somewhere" (20:54). It didn't. It never existed. `git log --all -i -G 'super.?team'` matches only soccer docs and CatiGoal fixtures, and `RESCUE_STAGE_TYPE_CHOICES` has Line, Maze, Simulation and Technical challenge (`rescue/constants.py:10-15`).

What the code already gives:
- **Rescue.** A host can add a second Line-type stage today (`rescue/forms.py:94-101`), and it gets its own maps and its own ranking (`compute_ranking(stage)`, `rescue/ranking.py:89`). What's missing is a participant that is two teams, because `RescueRun.team` is one `core.Team` (`rescue/models.py:228-234`), and the draw.
- **Rescue.** `stage_type` drives judging dispatch (`rescue/judging_line.py:46`, `rescue/judging_maze.py:45`) and the map rules (`rescue/models.py:31-39`). A literal `stage_type = "superteam"` would therefore break the Line/Maze judge. SuperTeam has to be a property *next to* the stage type, not a replacement for it (see Proposed design).
- **Soccer.** Standings are per stage (`soccer/standings.py:30`), so a separate table comes for free. But scoring (`points_win`, `bye_home_goals`) is per league (`core/models.py:262-312`). Match durations are per league in #41, which puts per-stage durations explicitly out of scope, and SuperTeam needs "20-minute slots" (#41).

**Options.**
- **A) A SuperTeam stage in the existing sub-league, both sports.**
  - Rescue: small, built on the current stage machinery.
  - Soccer: needs per-stage match durations (an extension of #41), and per-stage scoring if SuperTeam scoring ever differs. "Bye games are only worth three points" (11:14) equals today's `points_win = 3`, so scoring is not blocking yet.
  - `SIRST` leaves the catalog.
  - Effort: M (rescue) + M (soccer).
- **B) A separate league, both sports.**
  - Rescue loses what it asked for: the "same teams" have to be re-entered or copied per tournament, and the draw has to read another league's ranking.
  - Soccer works today.
  - Effort: S for soccer. Rescue gets a `RLST`-style catalog row plus cross-league team linking (M).
- **C) A stage for rescue, a league for soccer.**
  - Each sport gets what it runs today, at the price of two shapes for one concept, and a later migration if soccer moves to A "in the end".

**Suggested default:** A as the agreed target for both sports, with soccer running `SIRST` as a league (effectively C) until per-stage match durations exist. Rescue gets what it asked for now. Soccer keeps a format that works and moves when the platform supports it. [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`) then keeps `SIRST` as a catalog row marked transitional. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-10-2: How is a SuperTeam's composition modelled (both sports)?

This also answers D-SOC-07-2.

**Context.** The only requirement stated is "the same teams" without "manually map the actual competition to the super team, or export and import CSV files" (13:31). Rescue SuperTeam is "two teams teaming up" (13:20). In soccer today a super team is a fake team with an arbitrary country, because `Team.country` is required (`core/models.py:359`). The CatiGoal ingest spec notes that "32 are SuperTeam composites / Interview placeholders with empty affiliation (no country exists)" (`docs/superpowers/specs/2026-06-12-catigoal-match-ingest-design.md:104-105`).

**Options.**
- **A) A new SuperTeam entity** grouping 2+ teams that takes part in runs and matches.
  - Every consumer has to learn a second participant type: `StageEntry.team` (`core/models.py:450`), `Match.home_team/away_team` (`soccer/models/match.py:44-57`), `RescueRun.team`, standings, rescue ranking, public pages and My Matches.
  - Effort: L.
- **B) A generated `core.Team` row linked to its member teams.**
  - Data model: `Team.kind` (`regular`/`superteam`), a `SuperTeamMember(superteam, member)` table, and a `country` that is optional for super teams.
  - Everything that already takes a `Team` keeps working: entries, matches, runs, standings, ranking.
  - Cost: every "list the league's teams" query has to exclude super teams. Examples: the generator and run form (`rescue/forms.py:745,841`), `_execute` (`rescue/views.py:925`), team pages, documents, the individual ranking, and soccer's auto-entry (SOC-04).
  - Effort: M.
- **C) Runs with several teams.**
  - Rescue only. It does nothing for soccer matches, so the sports diverge.
  - Effort: M.
- **D) Don't model it: a plain team with an optional or mixed country** (soccer's current practice).
  - Cheapest, but it fails rescue's "same teams without manual mapping" and gives the draw nothing to work with.
  - Effort: S.

**Federation note:** under the federation proposal, every entered team carries a hub `team_gid`. Option B would mint identities for one-tournament composites unless `kind` excludes them. That needs a line in that spec, whichever option wins.

**Suggested default:** B. It reuses every participant path in both sports. The cost is a set of filters, not a parallel model, and it covers soccer's "no country" problem in the same change. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-10-3: How are SuperTeams paired?

**Context.** "We do the raffle based on the countries and the placement in the tournament, so we combine a bad team with a good team." / soccer: "Yeah, that's very similar for us." (13:20; soccer at 12:30). Nobody gave the exact rule. RES-10 asks: "Is the pairing rule the same every year? Which inputs (country, rank) are fixed?"

**Options.**
- **A) Automatic raffle from country + Main-competition placement.**
  - A pure function, like `rescue/schedule_generator.py`, fed by `compute_ranking(main_stage)` (rescue) or the stage standings (soccer).
  - It needs the exact rule first.
  - Effort: M.
- **B) Manual pairing only.**
  - A form to pick member teams per super team.
  - Effort: S.
  - It does nothing to stop same-country pairs.
- **C) Raffle with manual adjustment.**
  - A, followed by a preview the host can edit before committing, which is the same preview/commit pattern as the schedule generator (`rescue/views.py:803-961`).
  - Absences, late withdrawals or odd team counts can then be handled by hand.
  - Effort: M.

**Suggested default:** C, built so that B (all manual) is just "skip the raffle". The rule details are unconfirmed, and hosts need an escape hatch on the day. **The rescue people need to write down the rule** (inputs, team size, how country clashes and odd counts are resolved), and soccer needs to confirm that its draw is the same. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-12-1: Should the normalization group be derived automatically, or stay a typed value?

**Context.** "In the current CMS it's also pretty fucked, because we use the normalization group, which differs from the round, because you can be on different fields, right? … So a team always competes in the same round at the same time, but it shows a different normalization group." (19:42).

Code observations (not raised in the meeting):
- The generator assigns group numbers 1…N per call (`rescue/schedule_generator.py:126-131`). With rounds = maps enforced (`rescue/schedule_generator.py:176-179`), each generated group number maps to **exactly one map** in both Scrambled and Fixed mode.
- "Schedule more" (a real use case, 43:27) runs the generator again. Numbering restarts at 1, so day-2 runs on a *different* map share group "1" with day-1 runs, and the ranking normalizes them against one maximum (`rescue/ranking.py:122-133`).
- Runs added by hand have a blank group by default (`rescue/models.py:240`). All blank-group runs are normalized together, across maps.
- The run edit form shows the group as an unlabelled text box (`rescue/forms.py:723`; screenshot below).

| Today: generator preview (NORM. GROUP column; note the UTC times, RES-14) | Today: run edit form, free-text "Normalization group" |
|---|---|
| ![Schedule preview](../../design-review-2026-10/rescue-competition-model/res-before-schedule-preview.png) | ![Run edit](../../design-review-2026-10/rescue-competition-model/res-before-run-edit.png) |

**Options.**
- **A) Derive and hide.**
  - The ranking groups by a key computed from the run, for example `map_id` (Line/Maze) or `round_id` (Simulation, which has no maps).
  - Data model: drop the input. Keep the column for imported CMS values, or drop it.
  - Effort: S.
- **B) Keep it typed, add help text, make it required.** This fixes the blank-group case but not the "Schedule more" collision.
- **C) Derive with an override.**
  - The ranking uses the stored group when one is set, and the derived key otherwise.
  - The generator stops writing its own 1…N numbers. CMS imports keep their values.
  - Effort: S.

**Open sub-question for rescue:**
- What is the key: the map alone (which is what the generator produces), or map + day (RES-12's example)?
- What does Simulation normalize by?

**Suggested default:** C, keyed on the map for Line/Maze and on the round for Simulation, pending the rescue answer above. It removes both silent mis-normalizations and keeps an escape hatch for odd events. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-08-1: Should a draft map be blocked from use, or only warned about?

**Context.** "I also like how the download includes the draft map. Also, we saw zero errors from playing on a map that is a draft." / "That wasn't possible in the past, at least not in the old CMS." (48:22–48:40). The generator's map list, the run form and `_execute` don't check `is_finished` (`rescue/forms.py:848`, `rescue/forms.py:751`, `rescue/views.py:924`). The screenshot shows "Rescue Line Map 2" as **Draft** with 2 runs on it.

![Maps list: Map 2 is Draft and already has 2 runs](../../design-review-2026-10/rescue-competition-model/res-before-maps-list.png)

**Options.**
- **A) Hard block.**
  - Drafts are excluded from the generator, CSV import and run form, and the Judge screen refuses a run whose map is a draft.
  - Turning a map back to Draft while it has runs is refused, or needs a confirmation (my addition, not discussed).
  - Effort: S.
- **B) Warn and confirm** in each place. Effort: S.
- **C) Block scheduling, warn when judging.** Effort: S.

The PDF/JSON exposure of drafts is PUB-01 in [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).

**Suggested default:** A. It matches the old CMS and the meeting's reaction. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-09-1: How should runs and matches be numbered for "Jump to"?

**Context.** "The runs also don't receive an overall match ID for this 'jump to' field, right?" (1:12:35). "I would much prefer any given number to be unique, at least within the tournament." / "Yeah, makes sense." (1:13:17). People type plain numbers like "128" (1:12:49).
- `RescueRun` has only its database `pk` and `external_ref` (`rescue/models.py:206-269`).
- Soccer codes look like `SIR#1:05` and are unique per stage (`soccer/models/match.py:141-144,236-238`).
- PR #212 resolves soccer codes only.

**Options.**
- **A) One integer sequence per tournament, shared by matches and runs.**
  - Data model: a `number` column on `Match` and `RescueRun`, unique per tournament, handed out from a per-tournament counter when a match or run is created. Soccer codes stay as display codes.
  - UI: "Jump to 128" resolves to either sport. The number shows on the run overview, the judge screen, print and My Matches.
  - Migration: backfill existing rows.
  - Effort: M, in both sports.
- **B) One sequence per discipline.** Only valid if the two can never collide (for example soccer from 1, rescue from 5001). Otherwise "128" is ambiguous.
- **C) Prefixed code per league** (`RL-012`). Unique, but not the plain number people asked for.

**Suggested default:** A. It is exactly what was asked for, and uniqueness was agreed. Soccer needs to confirm that its staff can type the new numbers instead of `SIR#…` codes. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-02-1: What should the Line/Maze judge screen be?

**Context.** "You could technically score the map, once that functionality is implemented. But it's not yet." (41:50). "this is the screen the volunteers should probably be using for the actual procedure." (1:14:24). PR #219 does have table judge views:
- `templates/rescue/judge_line.html:42-101`: LoP inputs, a tile table, victim order.
- `rescue/judging_line.py:292-302` saves `judge_log`/`score`, sets `SCORED`, and never sets `time_seconds`.
- No sign-off step. `SIGNED` is only reachable through the Edit form's status dropdown (`rescue/run_writes.py:21`).
- Only Simulation records time, capped at 600 s (`rescue/judging.py:138`).

Referees get a 403 on these views. That part is RES-01 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

**Options.**
- **A) Port the CMS tablet judge UI** (map view, stopwatch, sign-off). Effort: L.
- **B) Extend the #219 table form** with time entry (mm:ss or stopwatch, capped at the map duration) and a team/referee sign-off that sets `SIGNED`. Effort: M.
- **C) Something new, designed with the rescue referees.** Effort: L+.

**Suggested default:** no suggestion on the final shape; that needs the rescue referees. Time capture and sign-off are needed under every option, so building them now (B's two pieces) is not wasted. This is a proposal to accept or reject.

**Outcome:** _pending_

---

### D-RES-13-2: Should document review and interviews be stages, and is that the same in both sports?

This also answers D-SOC-09-1.

**Context.** "At the same time, you would expect the documentation review to also become a stage at some point, right? Or interviews." (14:57). "I think interviews and the document evaluation are part of the main competition for us, at least the way it's structured right now." (15:24).
- **Rescue.** Document review is league-scoped (`rescue/urls.py:229-258`), gated to rescue leagues (`rescue/documents.py:100-110`), and pulled into the Main competition ranking next to the Technical Challenge stage (`rescue/ranking.py:115-116`).
- **Soccer.** Standings come only from matches (`soccer/standings.py`).
- #173's decision 6 asks the same about interviews ("`Stage.stage_type` already anticipates `onstage: {performance, interview}`").

**Options.**
- **A) No.** Rescue keeps them inside the Main competition. Soccer doesn't score them, and interviews are scheduling-only (SOC-08 / #173). Effort: S (record the decision).
- **B) A judged stage type in both sports**, whose scores a ranking can pull in like the Technical Challenge. Effort: L.
- **C) A judged stage type for soccer only.** Effort: M–L.
- **D) No stages, but rescue's document review is opened to soccer leagues.** This drops the rescue-only gate. Effort: M, owned by [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).

**Suggested default:** A. It is how rescue runs today, and soccer has not asked for scored judged categories. Record it in `docs/DESIGN.md`, and note on #173 that interviews are scheduling-only for soccer. How interviews are *scheduled* is for [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`) and #173. This is a proposal to accept or reject.

**Outcome:** _pending_

## Already decided in the meeting

These are not up for re-discussion in this PR.

- The UI says **"Field"**, and OnStage leagues say **"Stage"** for the same concept (37:20, 1:53:40).
- Keep the word **"stage"** for Main competition, Technical Challenge and so on (14:14–14:43). This was formerly D-RES-13-1.
- Rounds are named **`R1`, `R2`, `R3`…** (34:25). A bulk "I want seven of them" add is wanted (34:12–34:32).
- Everything a league needs should be reachable from the league page (33:53–33:57).
- **Scrambled** is the mode for Line and Maze (39:42). The "days = rounds / fields" rule is intended: "We can't rebuild a map on a single field per day; that's the rule." (40:01).
- Scheduling later days separately ("Schedule more") is a real use case (43:27).
- A run's round has to stay editable, because "you can shift runs if a team asks to have the run later" (40:54–41:12).
- The map editor's **"Finished"** becomes **"Status: Draft / Ready"** (31:42).
- The run edit form takes time as **minutes:seconds** (42:52).
- Run numbers must be **unique within the tournament** (1:13:17). Only the format is open (D-RES-09-1).
- A referee's own schedule (My Matches) becomes a feature shared by both sports (1:11:00). It is owned by [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; RES-01).

## Proposed design

This section assumes the suggested defaults. Dependencies are marked inline.

### Rounds and fields

- `RescueRound` stays tournament-wide (if D-RES-12-2 = A). Add an `order` integer so R2 sorts before R10. Today `rescue/views.py:169` sorts by name.
- Bulk add on the Rounds page: "Add N rounds with prefix `R`" creates `R<k+1>…R<k+N>` after the highest existing `R<n>` and skips existing names. Adding a single named round still works.
- Fields:
  - If D-RES-03-1 = A: rescue fields become `core.Field` rows linked to rescue leagues. `RescueRun.field` points at `core.Field`, and `rescue.RescueField` is removed by a data migration that runs after #231's `core/0024`. The digit rule is relaxed for fields linked only to rescue leagues, or a short name is generated (implementation choice). Name collisions with soccer fields are resolved by suffixing during migration.
  - If D-RES-03-1 = B: `RescueField` stays, and NAV-07 hides core fields on rescue leagues.
- Pages and links:
  - URLs stay `/t/<slug>/rescue/rounds/` and `/rescue/fields/` (or the core per-league field pages if D-RES-03-1 = A).
  - They are linked from the league page's "Rounds & fields" card ([2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`), NAV-03), from the stage page (replacing the bare counts at `templates/rescue/stage.html:60-61`), and from the Schedule page when a selection is empty.
  - The Schedule page links carry `?next=` so the host comes back (`core.nav.NextUrlMixin`, as the soccer fix-links do).
  - Where they sit in the sidebar tree is decided in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- The generator and run form list only fields usable by this league: empty `leagues` or containing this league (if D-RES-03-1 = A).

### Normalization (if D-RES-12-1 = C)

- `rescue/ranking.py` groups runs by `run.normalization_group or derived_key(run)`. `derived_key` is `map:<map_id>` for Line/Maze and `round:<round_id>` for Simulation (pending the rescue answer).
- The generator stops writing 1…N. The field becomes "Normalization group (override)", with help text: "Leave empty: runs on the same map are compared with each other."
- One-line help for Round / Run / Normalization group on the Rounds page, generator, run edit and ranking (RES-12).

### Draft maps (if D-RES-08-1 = A)

- The `maps` querysets in `RescueScheduleGeneratorForm` and `RescueRunForm` filter `is_finished=True`. `_execute` and CSV import skip draft maps with a reason ("map 'X' is a draft").
- The judge views return a clear error page for a run on a draft map.
- The map editor shows **Status: Draft / Ready** (RES-07). Switching a map with runs back to Draft asks for confirmation.

### Run numbers (if D-RES-09-1 = A)

- A per-tournament counter, either a `Tournament.next_fixture_number` column or a small `core.FixtureNumber` table locked on allocation (implementation choice). It feeds `RescueRun.number` and `Match.number`, both unique per tournament.
- Numbers are allocated on creation (generator execute, CSV import, manual add, soccer fixture generation). They are never reused, and gaps are fine.
- They are shown as the first column of the run overview (`templates/rescue/run_overview.html:74`), on the judge screen, on print, and in My Matches.
- PR #212's resolver accepts a plain integer and opens the run's judge page or the match's result page, subject to the permissions in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

### SuperTeam (if D-RES-10-1 = A/C, D-RES-10-2 = B, D-RES-10-3 = C)

Data model:
- `core.Team.kind`: `regular` (default) or `superteam`.
- `core.SuperTeamMember(superteam → Team, member → Team)`, unique per pair. The member teams must be `regular` and belong to the same league; whether cross-sub-league pairs such as Line + Line Entry exist is an open question for rescue.
- `Team.country` becomes optional for `kind=superteam` only.
- `core.Stage.is_superteam`: a boolean, sport-neutral. `stage_type` keeps its meaning (rescue `line`/`maze`/`simulation`; soccer `round_robin`/`swiss`/`single_elim`), so judging dispatch, map rules and fixture generators work unchanged. The "New Rescue stage" form shows "SuperTeam" as a choice and sets `stage_type` to the league's own type plus `is_superteam=True`. That gives rescue's "type SuperTeam, different stuff happens in the background".

Querysets:
- Superteam stages offer only `kind=superteam` teams.
- Every other team picker and list excludes them. Concretely: `rescue/forms.py:745,841`, `rescue/views.py:925`, team lists, documents, the individual ranking, and soccer's league-teams entry (SOC-04).

The draw:
- A pure `superteam_draw(teams_with_rank_and_country, size=2, rng)` returns proposed pairs.
- A preview page lets the host swap members, then "Create N super teams" commits. This is the same preview/commit pattern as the schedule generator.
- Input comes from the Main competition ranking (rescue) or the main stage standings (soccer).
- The rule itself comes from rescue (D-RES-10-3).

Ranking:
- A superteam stage has its own `RescueRankingConfig`, so a separate table comes for free.
- Document and Technical Challenge blending don't apply. The default mode for the superteam stage needs rescue input.

Maps:
- Maps are stage-scoped (`RescueMap.stage`, `rescue/models.py:166`), so a superteam stage needs its own maps. The editor's existing **Duplicate** covers copying. Whether SuperTeam reuses the main maps is a question for rescue.

Soccer:
- While soccer runs C, `SIRST` stays a league and its super teams can already use `kind=superteam` and the optional country.
- Moving to a stage needs per-stage match durations, an extension of #41.

### Document review and interviews (if D-RES-13-2 = A)

No model change. Add a short section to `docs/DESIGN.md`: rescue document review and interviews are part of the Main competition, not stages; soccer interviews are scheduling-only (#173, [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)).

## Implementation plan

Ordered. Each item is a separate implementation PR that references this spec and its issue.

**Ready now (no decision needed): bugs and polish**

1. **RES-14: the schedule generator shifts runs by the tournament's UTC offset.** Size S. Waits on: nothing. Ship first.
   - Cause: `RescueScheduleGeneratorForm.start_time` is a plain `DateTimeField` (`rescue/forms.py:829-832`). With `USE_TZ` and `TIME_ZONE = "UTC"` (`rcj_scoreboard/settings.py:121`) it is already UTC-aware, so the `timezone.is_naive` branch in `_generate` (`rescue/views.py:809-812`) never applies the tournament zone.
   - Evidence: the screenshots show it. The preview prints `09:00:00+00:00` and `10:00:00+00:00` (above), and the run overview of the same runs shows 11:00 and 12:00 Europe/Berlin (below).
   - Fix:
     - call `localize_datetime_fields(self, tournament, "start_time")` (`rescue/forms.py:76-92`) in the generator form's `__init__`;
     - drop the dead branch;
     - render preview times in local time (`templates/rescue/schedule.html:135`);
     - add tests with Europe/Berlin and America/Los_Angeles that assert the stored time, plus the intended +1 h on day 2.
   - Check staging and production for runs that were already generated.

   ![Run overview: generator 09:00 shows as 11:00; Map 2 is a draft; 11:18 run time on a 480 s map](../../design-review-2026-10/rescue-competition-model/res-before-runs.png)

2. **RES-04: run edit form.** Size M. Waits on: nothing.
   - The time is entered and shown as `mm:ss` (stored in seconds).
   - The time is capped at the map's `duration_seconds` (`rescue/models.py:183`), or at 600 s for Simulation, in `RescueRunForm.clean` (`rescue/forms.py:760-790`). The run overview above shows 11:18 accepted on a 480 s map.
   - A one-click "Reset run" sets Pending and zeroes score/time/adjustment, and also clears `judge_log`, which today survives a reset and reloads in the Judge screen (`rescue/judging_line.py:321`).
   - `adjustment` is relabelled "Score adjustment (%)".
   - Ask rescue: what the "best attempt" checkbox was (1:08:43). It was not found in the code.

3. **RES-07: map editor polish.** Size M. Waits on: nothing. "Finished" → "Status" was decided at 31:42.
   - **Status: Draft / Ready** replaces "Finished" in the Line and Maze editors and the map list (`templates/rescue/map_editor.html:40`, `templates/rescue/maze_map_editor.html:36`, `templates/rescue/maps_list.html:43,51`).
   - A visible "Set start tile" hint, findable by searching "start". Today the start is a checkbox in the right-click modal (`static/js/rescue_map_editor.js:1591`).
   - Readable tile names or tooltips instead of `tile-0`… (`static/js/rescue_map_editor.js:1396-1400`).
   - An always-visible legend (click to place, click again to rotate, right-click for properties). Today it is a small paragraph under the palette (`templates/rescue/map_editor.html:84-88`).
   - **Save map** stands out from the roughly 12 toolbar buttons (`:54`).
   - The "Number" box (30:28) is still unidentified. Ask rescue.

   ![Line map editor: Finished checkbox, Save map among the toolbar buttons, tiles named tile-0…](../../design-review-2026-10/rescue-competition-model/res-before-map-editor.png)

4. **RES-06 (most of it): generator UX.** Size M. Waits on: nothing for these items.
   - Checkbox lists with select all/none instead of bare multi-selects.
   - Real tabs for CSV / Generator.
   - Default the start to the tournament start date, and refuse runs outside the tournament dates.
   - Default the start time of day to the tournament daily time window (`day_starts_at`, or the league's override). The time window is a building block planned in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`); until it exists, the date alone is defaulted.
   - Show days = rounds ÷ fields with the one-map-per-field-per-day reason.
   - One line per mode.
   - **Execute** → "Save N runs".
   - List the stage's existing runs.
   - Warn about overlaps on the same field and time (suggestion).

5. **RES-11 (part): bulk-add rounds and natural sorting.** Size S. Waits on: nothing, because bulk add is useful under every option. The `order` field is described in Proposed design.

6. **RES-12 (part): help text** for Round / Run / Normalization group. Size S. Waits on: nothing.

7. **NAV-07 ([2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`)): hide soccer "Venues" and "Teams & fixtures" on rescue leagues.** Size S. Waits on: nothing. This is correct under either D-RES-03-1 option.

**Waiting on a decision**

8. **RES-08: draft maps.** Size S. Waits on: D-RES-08-1.
9. **RES-12 (rest): derived normalization group.** Size S. Waits on: D-RES-12-1, plus the rescue answer on the key.
10. **RES-11 (rest): rounds and fields links from league, stage and schedule pages.** Size S. Waits on: D-RES-12-2, and on [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`) for where they appear in the tree (NAV-03, NAV-14).
11. **RES-03: one field model.** Size L. Waits on: D-RES-03-2 (PR #231 merged or reworked), then D-RES-03-1. It also feeds SETUP-03's field count ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)).
12. **RES-09: run and match numbers.** Size M. Waits on: D-RES-09-1, PR #212 and NAV-13 (the jump box itself).
13. **RES-02: judge screen.** Size L. Waits on: D-RES-02-1. Time and sign-off can start now. Who may open it is D-RES-01-1 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).
14. **RES-10 / SOC-07: SuperTeam.** Size L, split as:
    - 14a: `Team.kind` + `SuperTeamMember` + optional country, with queryset exclusions (D-RES-10-2).
    - 14b: the rescue superteam stage, `Stage.is_superteam` (D-RES-10-1).
    - 14c: the draw with preview and adjust (D-RES-10-3 plus the written rule).
    - 14d: soccer per-stage durations, a #41 extension, only when soccer moves from `SIRST` to a stage.
15. **RES-13: record the decision** in `docs/DESIGN.md` and comment on #173. Size S. Waits on: D-RES-13-2.

## Out of scope / handled elsewhere

- **[2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`):**
  - RES-01: referees judging rescue runs and seeing them in My Matches (D-RES-01-1, D-AUTH-04-2), and the 403 on the judge views (`rescue/judging_line.py:209`, `EditorRequiredMixin`).
  - Whether a scorekeeper may run the generator (D-ACCESS-05-1).
  - Builds on [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md).
- **[2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`):** the league home page (NAV-03, D-NAV-03-1); where Rounds & fields appear in the tree and retiring the rescue hub (NAV-14); hiding Venues on rescue leagues (NAV-07); breadcrumbs (NAV-04). D-NAV-03-2 is answered here by D-RES-12-2.
- **[2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`):** draft maps in the PDF, JSON and public editor (PUB-01); scores per day by round (PUB-04); the team "where do I need to be" page that shows fields (PUB-06).
- **[2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`):**
  - The `SIRST` catalog row (D-SETUP-01-3, which follows D-RES-10-1).
  - The ranking default of best 7 with 60/20/20 (RES-05, D-SETUP-06-1).
  - Rounds/fields/maps in the setup checklist and templates (SETUP-03, SETUP-04).
  - The tournament daily time window (`day_starts_at` / `day_ends_at`, overridable per league) that the generator's start time defaults to (RES-06).
- **[2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`):**
  - Interview scheduling and the removal of Reservations (SOC-08, RDOC-09, #173 / #152).
  - Document submission and review (RDOC).
  - RES-13 here only decides whether those are *stages*.
- **[2026-10-14-soccer-dropouts-manual-scheduling-design.md](2026-10-14-soccer-dropouts-manual-scheduling-design.md) (`docs/spec-soccer-swiss-dropouts`):** soccer no-shows and withdrawals. Super teams in soccer stages must respect those rules once SOC-07 moves to a stage.
- **GitHub:**
  - PR #231 (Venue → Field rename, open);
  - PR #209 / #203 (venue multi-league UI, open);
  - #196 (closed);
  - PR #212 / #204 (Jump to, open);
  - #41 (per-league match durations, open);
  - #173 / #152 (interviews, open);
  - PR #215 / #77 (dead-end fix-links, open);
  - PR #219 (Rescue CMS port, merged).
