# Access matrix and role model

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-ACCESS-00-1, D-ACCESS-00-2, D-ACCESS-00-3, D-ACCESS-01-1, D-ACCESS-03-1, D-ACCESS-05-1, D-AUTH-02-1, D-AUTH-03-1, D-AUTH-05-1, D-RES-01-1, D-AUTH-04-2, D-AUTH-07-1); issue drafts ACCESS-00 to ACCESS-05, AUTH-01, AUTH-02, AUTH-03, AUTH-05, AUTH-07 (roster part), RES-01
**Related specs:** [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md) (role-model base, adopted here), [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md) (#9, today's predicates), [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §10.3 (the v1 matrix this replaces), `2026-10-08-federation-design.md` on branch `docs/federation-proposal` (§9 volunteers: `user_roles(role, event, league)` become extra roles)
**Depends on / blocks:** blocks [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; D-NAV-10-1, NAV-15), [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`; D-AUTH-02-2, volunteer role grants), [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; RES-01, RES-02 judging rights); reads from [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`; D-PUB-03-1, PUB-01/02), [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; D-RES-12-2, rounds and fields scope), [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; SETUP-04 wizard)

## Summary

Nobody can say today who may do what. Access is decided by five view mixins, four predicates in `core/scopes.py`, three one-off visibility overrides, checks hand-written inside `post()`, a second copy of the role logic for the sidebar, and template flags. Soccer follows the v1 spec, and rescue kept the source CMS's "reads are public, only writes are checked". The two disagree on about a dozen capabilities. Every permission surprise in the meeting (the 403 on "add field", the public map editor, the referee with no Judge button, the reviewer who could reach the queue only by URL) traces back to this.

The meeting decided the direction: roles are fixed in code, a role decides what its holder sees, committee members are limited to one sport, and hosts get a users panel in setup (1:41:42 to 1:43:16). The 2026-09-30 league-scoped access spec (status "proposed, deferred") already designs most of the role model: per-league `ADMIN`/`JUDGE` grants replace the tournament-wide `EDITOR`, hosts manage access, and navigation and views use the same scope helpers. **This spec adopts that model as its base.** It adds what the 09-30 spec does not cover: a sport-wide grant for committee members, the full role × capability matrix, a capability registry and a URL × role test, what referees, tablets and reviewers may see, how non-host roles see a private tournament, field-tablet accounts, rescue run assignment, and the users panel.

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-ACCESS-00-1 | Keep today's tournament-wide EDITOR? | A) keep as scorekeeper · B) drop for committee + tablets · C) keep, but scoped | none | **C, as in 09-30**: EDITOR becomes `JUDGE` grants | maintainers | ACCESS-01/02/05, AUTH-02/03/05 |
| D-AUTH-02-1 | How is a sport-scoped role modelled? | A) `league_type` on membership · B) per-league rows (09-30) · C) per-sport roles · D) B plus a sport-wide grant | by sport (1:42:06) | **D**: 09-30 rows, plus "all leagues of one sport" | maintainers | AUTH-02, AUTH-03 |
| D-ACCESS-00-2 | Who changes tournament-wide things under sport scoping? | A) host only · B) committee for their sport's parts · C) committee all but accounts | B (05:17, 1:41:02) | **B**, with the list in this spec | soccer + rescue + maintainers | ACCESS-01/02, AUTH-02/03, NAV-10 |
| D-ACCESS-05-1 | May a scorekeeper generate schedules? | A) host/admin only · B) scorekeepers too · C) keep the difference | none | **A** (follows from 09-30's `JUDGE`) | soccer + rescue | ACCESS-05 |
| D-ACCESS-00-3 | What do referees, tablets and reviewers see beyond their own work? | A) own work + public · B) read-only internal views · C) A + full sport schedule | "only sees specific stuff" (1:41:44) | **C** | soccer + rescue | ACCESS-03, PUB-03, RES-01 |
| D-ACCESS-03-1 | How does a non-host role see a private tournament? | A) view-only REFEREE membership · B) derive from links and grants (c8b08e1) · C) a new generic role assignment | none | **A + guard**: view-only REFEREE membership; internal data only through named capabilities | maintainers | ACCESS-03, AUTH-02, AUTH-07 roster, PUB-03, RES-01 |
| D-ACCESS-01-1 | What holds the capability registry? | A) in-repo Python module · B) django-rules · C) DB Permission/Group | "hardcode the roles" (1:41:44) rules out C | **A**, built on the 09-30 scope helpers | maintainers | ACCESS-01/02/04 |
| D-AUTH-03-1 | Where does the users panel live? | A) wizard step · B) standing setup page · C) both | wizard and/or side panel (1:42:46 to 1:43:16) | **C** | maintainers | AUTH-03 |
| D-AUTH-07-1 | Does a site-admin creator get a HOST row? | A) always create it · B) rosters list inherited admins | none (57:47) | **A**, and the users panel also shows inherited admins | maintainers | AUTH-07 roster, AUTH-03 |
| D-AUTH-05-1 | Personal vs shared field-tablet logins | A) personal only · B) shared tablet · C) both | C, "open for discussion" (1:10:26) | **C** | soccer + rescue | AUTH-05, D-RES-01-1 |
| D-RES-01-1 | Does a rescue run assignment allow scoring? | A) assigned referee only · B) any eligible referee · C) no, tablets/scorekeepers score · D) per tournament | schedule either way (1:11:22) | **A**, same as soccer | rescue + maintainers | RES-01, RES-02 |
| D-AUTH-04-2 | One shared assignment model or rescue-specific? | A) shared model · B) `RescueRunReferee` + shared reader | "one of the commonalities" (1:11:00) | **B**, with one shared "my schedule" reader | maintainers | RES-01 |

Every "suggested default" below is a proposal from the spec author, to accept or reject on this PR. None of them was decided in the meeting.

### How the 2026-09-30 spec answers these

| Decision | What the 09-30 spec says | Status |
|---|---|---|
| D-ACCESS-00-1 | Remove `EDITOR`; migrate each editor to a `JUDGE` grant on every existing league ("Existing editor migration") | **answered** (option C at league level) |
| D-AUTH-02-1 | `LeagueMembership(user, league, role)` with `ADMIN`/`JUDGE` ("Role model") | **answered as B**; the meeting wants a sport scope, so this spec proposes D |
| D-ACCESS-00-2 | "Resources that genuinely span the whole tournament remain host-only"; league-owned ones need league admin | **partly**: it does not list which resources are which |
| D-ACCESS-05-1 | `JUDGE` "cannot alter league configuration" | **answered implicitly** (A) |
| D-ACCESS-01-1 | `core/scopes.py` stays the single source of truth; nav and views use the same helpers | **partly**: it has helpers but no per-URL capability list |
| D-AUTH-03-1 | "Add a host-only league-access section to the existing tournament member management surface" | **partly**: no such surface exists on `main` (only Django admin, `core/admin.py:93-100`) |
| D-RES-01-1 | "`RefereeLeagueEligibility` remains a scheduling constraint, not an authorization grant" | **rules out B**; silent on rescue assignment |
| D-ACCESS-00-3, D-ACCESS-03-1, D-AUTH-05-1, D-AUTH-04-2, D-AUTH-07-1 | not covered | **open** |

Where this spec departs from the 09-30 spec, it says so: the sport-wide grant (D-AUTH-02-1), a view-only `REFEREE` membership next to `HOST` (D-ACCESS-03-1), and committee members granting roles to volunteers (the 09-30 non-goal "giving league administrators authority to grant roles", narrowed by the meeting at 1:52:51).

### D-ACCESS-00-1: Keep today's tournament-wide EDITOR role?

**Context.** `TournamentMembership.Role` has `HOST` and `EDITOR` (`core/models.py:199-206`). An editor enters results in every league of both sports (`core/scopes.py:71-73`), creates rescue maps and schedules (`rescue/views.py:416,790-793`), and reads team PII (`core/views/team.py:15-24`), but cannot set anything up. EDITOR was not mentioned in the meeting. The meeting asked for committee members limited to one sport (1:42:06) and described tablets "with access to the system" for scoring (1:09:52). The screenshots confirm that an editor gets the same bare 403 as a stranger on setup pages (see AUTH-01 below).

**Options.**
- **A) Keep EDITOR as a tournament-wide "scorekeeper".** No migration. But a rescue scorekeeper keeps soccer write access, which is exactly what the 09-30 spec calls "broader write access than an operator's assignment requires", and two systems (EDITOR plus league grants) stay in parallel.
- **B) Drop it; use committee members and tablet accounts.** Clean, but a results desk that works across both sports needs two grants, and there is no "score only" role for a person (only for a tablet).
- **C) Keep the scorekeeper idea, but scoped.** This is the 09-30 spec: `JUDGE` per league (or per sport, if D-AUTH-02-1 = D). Data model: `LeagueMembership`. Migration (09-30 "Existing editor migration"): each EDITOR row becomes one `JUDGE` row per existing league, then `EDITOR` is removed from the role choices and from `_EDIT_ROLES` (`core/scopes.py:10`). UI: the users panel offers "Judge" with a scope. Effort: L (every `EditorRequiredMixin` and `can_enter_results` caller, about 23 views plus the rescue `post()` checks).

**Suggested default:** C, exactly as the 09-30 spec migrates it. A results desk across both sports holds `JUDGE` in both sports, which is one row each if D-AUTH-02-1 = D.

**Outcome:** _pending_

### D-AUTH-02-1: How is a sport-scoped role modelled?

**Context.** "Also maybe for the people who only have privileges to edit soccer or rescue, like committee members" / "yeah yeah yeah" (1:42:06). The 09-30 spec scopes grants per league and deliberately does "not automatically grant access when a new league is created". The ported volunteer manager also scopes per league: Supabase `user_roles(role, event, league)` and `chairs_league()` (federation spec §9). A sport already exists in the data: `League.league_type` is `soccer`, `rescue` or `onstage` (`core/models.py:249-259`).

**Options.**
- **A) A `league_type` field on `TournamentMembership`** (empty = whole tournament). Small change, but `TournamentMembership` is unique per (user, tournament) (`core/models.py:211-213`), so one person cannot be soccer judge and rescue admin. It also cannot express one league.
- **B) Per-league rows (`LeagueMembership`, the 09-30 spec).** Most precise; matches the volunteer manager. A committee member of five rescue leagues needs five rows, a new rescue league needs a new grant, and creating a league is a host action (no league exists to scope the grant to).
- **C) Fixed per-sport roles** ("Rescue committee", "Soccer committee"). Easy to read, but the role list grows with every sport, and there is still no per-league option.
- **D) B plus a sport-wide grant.** `LeagueMembership` holds either one league or one sport (check constraint: exactly one is set). A sport-wide grant covers that sport's leagues, including ones created later. The scope helpers from the 09-30 spec (`leagues_judgeable_by`, `leagues_administerable_by`) union both kinds, so callers do not change. UI: the users panel offers "All Rescue leagues" or a list of leagues. Migration: none beyond the 09-30 one. Effort: B plus S.

**Suggested default:** D. It keeps every guarantee of the 09-30 spec and gives committee members the sport scope the meeting asked for, including creating leagues in their own sport (if D-ACCESS-00-2 = B). The model may need a less league-specific name (for example `StaffGrant`); naming is open.

**Outcome:** _pending_

### D-ACCESS-00-2: Who changes things that belong to the whole tournament?

**Context.** "Everybody who's interested in soccer only sees that" (05:34); "inside the section you then see league, teams and referees related to rescue" (1:41:02). On `main` almost every setup page is host-only (82 of 165 routes). Some data is already owned by one league: teams (`Team.league`, `core/models.py:357`) and stages. Some is tournament-wide but tagged: referees have league eligibility (`soccer/models/referee.py:123`), and soccer venues list the leagues they serve, with an empty list meaning any league (`core/models.py:397-416`; sharing UI in PR #209). Rescue rounds and fields are tournament-wide but only used by rescue (`rescue/models.py:120,143`).

**Options.**
- **A) Host only**, for anything not owned by one league. Simplest, and the 09-30 spec's wording. Committee members then cannot add a referee or a field for their own sport, which is the kind of request at 1:33.
- **B) Committee members change the parts tagged with their sport; the host keeps the rest.** Needs one rule per shared object (list under "Proposed design").
- **C) Committee members get everything except account management.** Two committees can then overwrite each other's tournament settings.

**Suggested default:** B. Host-only stays: tournament settings and visibility, deleting or archiving, the users panel, shared venues used by both sports, and mail to everyone. Rescue rounds and fields follow D-RES-12-2 ([2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)); either way they are rescue-only data, so the rescue committee may edit them.

**Outcome:** _pending_

### D-ACCESS-05-1: May a scorekeeper generate and change schedules?

**Context.** Soccer fixture generation, Swiss rounds and auto-place are host-only (`core/actions.py:74,135`). The rescue schedule generator lets editors execute (`rescue/views.py:790-793`). Nobody discussed it.

**Options.**
- **A) Host and admins only, in both sports.** Rescue gets stricter. Follows from the 09-30 `JUDGE` definition. Migration: today's rescue editors who build schedules need an `ADMIN` grant instead of the migrated `JUDGE`.
- **B) Scorekeepers too, in both sports.** Soccer gets looser; `JUDGE` becomes "judge plus scheduling", which blurs the 09-30 split.
- **C) Keep the difference and record it in the registry as intended.**

**Suggested default:** A, because a schedule is league configuration and a scorekeeper or tablet should not be able to regenerate it on event day.

**Outcome:** _pending_

### D-ACCESS-00-3: What may referees, field tablets and reviewers see beyond their own work?

**Context.** "When you assign the role someone, that someone then only sees specific stuff" (1:41:44). The reviewer summed up today's state: "I have the same permissions as a public user, just also while logged in" (1:04:38). On a public tournament they also see the rescue map editor with every map, drafts included, because rescue reads are open (`rescue/views.py:395,458`). This also answers D-PUB-03-3 (who sees an undisclosed ranking).

![before: the reviewer (no role) opens the rescue map editor; Save is shown but refused](../../design-review-2026-10/access-matrix-roles/access-before-reviewer-map-editor.png)

**Options.**
- **A) Own work plus what the public sees.** Smallest exposure. A referee cannot check the field order for the rest of the day.
- **B) Read-only view of their sport's internal pages** (full schedule, all runs with maps, undisclosed rankings). Convenient, but any referee could read tomorrow's maps, which the meeting ruled out for participants (47:52) and which referees in a youth competition may pass on.
- **C) A, plus the full schedule of their sport** (times, fields, teams; no maps for unplayed runs, no undisclosed rankings, no PII).

**Suggested default:** C. It matches "only sees specific stuff" and still covers "I need to be at the field right after the lunch break" (1:11:28). Under C an undisclosed ranking is visible to host, admins and judges only, never to referees, tablets, reviewers or view-only members.

**Outcome:** _pending_

### D-ACCESS-03-1: How does a non-host role see a private tournament?

**Context.** `tournaments_visible_to` admits public tournaments, region admins and **any** `TournamentMembership` (`core/scopes.py:27-36`). The undisclosed rescue ranking also admits any membership (`rescue/views.py:1145-1155`). Referees and reviewers have no membership, so three one-off overrides exist: `MatchEditAccessMixin.ensure_visible` (`soccer/views/match_edit.py:87-92`), the reviewer mixin (`rescue/review.py:880-922`), and nothing for "My matches", which 404s on a private tournament (`core/views/referee.py:104`). Referees will reach a tournament through three doors: a host links a `Referee` to a login, a referee joins with the tournament's join code, or a host approves a volunteer request (planned building blocks, see "Building blocks" below). Nothing today records who took part once a referee is unlinked. `origin/fix/referee-private-tournament-visibility` (c8b08e1) prototypes option B: it adds `Referee.user` to `tournaments_visible_to`, visibility only.

**Options.**
- **A) View-only REFEREE membership, plus a guard on internal data.** `TournamentMembership.Role.REFEREE` grants visibility and nothing else. It is created when a referee joins with the join code, is linked to a login by a host, or has a volunteer request approved. It is the one way non-host participants see a private tournament, and it stays as the record of who took part. The guard: no internal data (undisclosed rankings, maps of unplayed runs, internal schedules, planning data) is gated by "has any membership"; each is a named capability from the registry (ACCESS-01), and `REFEREE` holds none of them.
  - *For:* one visibility mechanism that every way in feeds; `tournaments_visible_to` keeps its membership rule; the join code and volunteer request only create a row; the participation record survives unlinking.
  - *Against:* it departs from the 09-30 spec, which shrinks `TournamentMembership` to `HOST`. Any "any membership" check would leak to view-only roles, so `_can_view_ranking` must be replaced first (plan item 2) and the URL × role test (ACCESS-02) must include a view-only member. Revocation is manual: visibility outlives the referee link until the host removes the membership.
- **B) Derive visibility from links and grants (c8b08e1, extended).** `tournaments_visible_to` unions: host memberships, `LeagueMembership` grants, linked `Referee` rows, `RescueDocumentReviewer` grants, and device accounts. The three overrides collapse into this one predicate. The join code and volunteer request create the linked `Referee` and no membership.
  - *For:* revoking the link or grant revokes visibility on the next request, automatically. It follows the 09-30 rule "do not retain two competing authorization systems" and needs no new role.
  - *Against:* no record of who took part once a link is removed, and the predicate grows with every new kind of participant. The internal-data checks still have to move to named capabilities.
- **C) A new generic role-assignment table** that replaces both. Most uniform; largest change, and it duplicates what `LeagueMembership` already stores.

![Prototype build with a view-only REFEREE membership: the referee sees an undisclosed ranking](../../design-review-2026-10/access-matrix-roles/access-before-ranking-undisclosed-referee.png)

*Prototype build with a view-only `REFEREE` membership. Because `_can_view_ranking` admits any membership, the referee sees a ranking marked "Not publicly disclosed". On `main` the same request returns 404, because no such role exists yet. This is the leak the guard prevents.*

**Suggested default:** A + guard. Every way a referee arrives (host link, join code, volunteer request) ends in the same row, which also answers "who took part". The risk that counts against A, internal data leaking to anyone with a membership, is removed by the guard, and the guard is needed whatever is chosen: internal data moves to named capabilities in ACCESS-01 anyway. The prerequisite is ready now: replace the "any membership" check in `_can_view_ranking` (plan item 2) before anything creates a `REFEREE` row. Staff and reviewer grants keep their own path into `tournaments_visible_to`. If A is accepted, the c8b08e1 branch is closed.

Sub-questions for review:
- **Revocation.** The host removes the membership in the users panel. When a host unlinks a referee, the participation record is kept, but should visibility drop at the same time (for example, the row is kept but marked inactive) or only when the host removes it?
- **Generalise to "participant"?** Open, not decided: should `REFEREE` become a view-only "participant" role that also covers reviewers, tablets and volunteers, instead of each seeing the tournament through its own grant?

**Outcome:** _pending_

### D-ACCESS-01-1: What mechanism holds the capability registry?

**Context.** No list says which capability a URL needs. The v1 matrix (§10.3, `2026-04-15-rcj-scoreboard-design.md:806-823`) already disagrees with the code: it gives editors setup and fixture rights, and the code does not. PR #213 puts the archive lock in `RoleRequiredMixin`, so rescue writes checked inside `post()` (`rescue/views.py:416,485,792,1045,1192`) and the team-portal POSTs would still write to an archived tournament. "Hardcode the roles" (1:41:44).

**Options.**
- **A) An in-repo Python module** (`core/capabilities.py`): capability name → scope, predicate from `core/scopes.py`, public-readable flag. Read by a view mixin, a template tag, the nav context, the docs generator and the tests. No new dependency.
- **B) django-rules.** A known library with a template tag and DRF integration, but another layer next to `core/scopes.py`, and its rules still call our predicates.
- **C) Django's `Permission`/`Group` tables.** Roles become database rows that hosts could edit, which contradicts "hardcode the roles".

**Suggested default:** A. The 09-30 spec already makes `core/scopes.py` the one source of truth; the registry is the table that names, per capability, which of those helpers applies.

**Outcome:** _pending_

### D-AUTH-03-1: Where does the users panel live?

**Context.** "For tournament setup, probably a small menu where you have admin accounts, but not with full admin, like for the committee members… where you can assign them the roles" (1:42:25 to 1:42:46). "Put it into maybe the tournament wizard" / "an extra side panel or so with users" (1:42:46 to 1:43:00). "Kind of like volunteers, like below volunteers" (1:43:16). Today memberships exist only in Django admin (`core/admin.py:93-100`); `can_manage_members` (`core/scopes.py:76-77`) is never called.

**Options.**
- **A) A step in the tournament setup wizard** (SETUP-04, [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)). Seen once at setup; access changes during the event (a new tablet, a revoked judge) need another way in.
- **B) A standing "Users & roles" page** in the setup section of the sidebar, next to Volunteers.
- **C) Both: the page is the real thing, and the wizard step embeds or links to it.**

**Suggested default:** C. Access changes during the event, so a standing page is needed; the wizard step keeps first-time setup in one flow.

**Outcome:** _pending_

### D-AUTH-07-1: Does a site-admin creator get a HOST row?

**Context.** "It says every host editor of this tournament, which should include me, because I just created the tournament" (57:47). `TournamentCreateView` creates the HOST row only `if not self.request.user.is_superuser` (`core/views/tournament.py:70-75`). The reviewer roster reads only memberships plus linked referees (`rescue/review.py:498-515`), so a site-admin creator is missing.

![before: RL reviewers page as the site-admin creator; only the referee is listed](../../design-review-2026-10/access-matrix-roles/rdoc-before-reviewers.png)

**Options.**
- **A) Always create the HOST row for the creator**, site admins included. Every roster built from memberships is then right. Existing tournaments have no `created_by` field; the creator can be backfilled from the auditlog CREATE entry, because `Tournament` is audit-registered (`core/models.py:561-562`), or added by hand in the users panel.
- **B) Keep no row; rosters also list site and region admins of the tournament.** Every roster needs the extra query, and a site admin would appear in every tournament's roster.

**Suggested default:** A for the creator. The users panel additionally lists inherited site and region admins, read-only and labelled "inherited", as AUTH-03 already asks. Rosters built from memberships read them by role: with D-ACCESS-03-1 = A, each roster's rule (AUTH-07) decides whether view-only `REFEREE` members appear.

**Outcome:** _pending_

### D-AUTH-05-1: Personal accounts or shared field-tablet accounts for scoring?

**Context.** "They get the tablets… they don't have their own login, but they get logged in… they just enter results for run ID so-and-so" (1:09:46 to 1:09:58). "If you give them a tablet at the field, it probably makes more sense to use a generalized account. Otherwise they would need to accept the mail on the phone" / "I think that's discussable, the login" (1:10:22 to 1:10:42). The magic link is single-use and bound to the browser that asked for it (`core/views/auth.py:65-86`). Today a shared tablet account would have to be a full EDITOR (`core/models.py:199-206`). Soccer has per-match device tokens for the referee app (`soccer/models/referee_app.py:11`).

**Options.**
- **A) Personal accounts only.** Full attribution; awkward sign-in on a shared device.
- **B) Shared tablet accounts only.** Easy at the field; no per-person attribution and no personal schedule.
- **C) Both.** Personal accounts for "My schedule" and reviews; tablet accounts for scoring at a field. A tablet is paired by scanning a join-code-style QR code (see "Building blocks").

**Suggested default:** C. A tablet is a host-created device account (a `User` row marked as a device, no mailbox) holding a `JUDGE` grant for its sport or leagues. It signs in by scanning a one-time pairing QR code shown in the users panel, built like the join code (a code the host can rotate or disable, drawn by the shared server-side QR renderer) but single-use and bound to one device account. The host can revoke it. A `User`-backed account works with the 09-30 helpers unchanged; a bare token would not, because `_resolve_principal` accepts only `User` (`core/scopes.py:13-20`). Narrowing a tablet to one field is a later option.

**Outcome:** _pending_

### D-RES-01-1: Does a rescue run assignment let a referee score from their own account?

**Context.** "I don't think the logic that you can actually assign a referee to a run is implemented in rescue… that logic only works for soccer" (1:10:43). "Even if you don't have the right to then score it with your account… you can still see your schedule" (1:11:06 to 1:11:28). `RescueRun` has no referee field (`rescue/models.py:206-270`); the judge views need `can_enter_results` (`rescue/judging_line.py:209`, `rescue/judging_maze.py:130`, `rescue/judging_simulation.py:84`). Soccer lets an assigned referee score their own match (`soccer/permissions.py:7-16`). This also answers D-AUTH-04-1.

![before: the rescue run list as the referee, with no Edit or Judge; the Judge URL returns 403](../../design-review-2026-10/access-matrix-roles/access-before-runs-referee-no-edit.png)

**Options.**
- **A) Only the referee(s) assigned to that run**, like soccer's `can_edit_match`. Same rule in both sports (ACCESS-05).
- **B) Any referee eligible for the league.** The 09-30 spec rules this out: eligibility "remains a scheduling constraint, not an authorization grant".
- **C) No: the assignment only fills the schedule; scoring happens on a judge or tablet account.**
- **D) A per-tournament switch between A and C.**

**Suggested default:** A. It is the soccer rule, and it does not force personal scoring: a rescue event can still score on tablets (C in practice) by not linking referees to logins. Needs the rescue people to confirm.

**Outcome:** _pending_

### D-AUTH-04-2: One shared assignment model, or a rescue-specific one?

**Context.** "That should probably become one of the commonalities in the system, right?" / "Yeah, I think it makes sense" (1:11:00). `MatchReferee` is soccer's assignment (`soccer/models/referee.py:192`); "My matches" reads only it (`core/schedule.py:15-25`). `Referee` lives in `soccer` but is already used by rescue (`rescue/review.py:66`).

**Options.**
- **A) One shared model** (an "officiating assignment" to a match or a run). Needs a generic target or two nullable FKs, and moving `Referee` to `core`.
- **B) `RescueRunReferee(run, referee)`**, mirroring `MatchReferee`, plus one shared reader in `core/schedule.py` that returns both kinds in time order for "My schedule".

**Suggested default:** B. The commonality the meeting asked for is what the referee sees, and B delivers that without a cross-app model migration. Moving `Referee` to `core` can follow separately.

**Outcome:** _pending_

## Already decided in the meeting

Not up for re-discussion in this PR:
- Roles are fixed in code, and a role decides what its holder sees: "I think we should hard code the roles… someone then only sees specific stuff" / "that makes sense" (1:41:42 to 1:41:55).
- Some staff roles are limited to one sport, for example committee members (1:42:06).
- Hosts get a small panel in tournament setup to add non-full-admin accounts and assign roles; CatiGoal is the reference (1:42:25 to 1:43:13). Only its placement is open (D-AUTH-03-1).
- Volunteers are auto-assigned to leagues from the role they chose, and committee members then assign the roles that let them "do something in the scoreboard" (1:52:28 to 1:52:58). Where volunteers come from is D-AUTH-11-1/2 ([2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)).
- A referee sees their own schedule, rescue runs included, as a feature shared by both sports (1:11:00 to 1:11:35).
- Reviewers get a "My reviews" entry next to "My matches" (1:05:57, "Definitely"). Built in RDOC-06 ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)).
- The public reads scores but cannot write them (49:40); participants must not get tomorrow's maps (47:52). Built in PUB-01/PUB-04 ([2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`)).

## AUTH-01 finding: the "Forbidden" at 1:33 was most likely the wrong account

At 1:33:13 the tournament creator got a bare "403 Forbidden" on soccer "add field" and "New referee", a minute after team, stage and fixture creation (also host-only) had worked. The screenshots on `main` (727d055) reproduce the 403 for `editor@example.com` (EDITOR member) and for `rescue.referee.one@example.com` (no membership), on GET and POST of venue create, referee create and auto-plan. They do **not** reproduce it for `host@example.com` (HOST, region admin) or for the superuser. All these views use the same `HostRequiredMixin` (`core/views/venue.py:53`, `core/views/referee.py:116`, `core/views/team.py:55`, `core/views/stage.py:62`), so one account cannot pass for teams and fail for venues.

So this is most likely a request made with another signed-in account (Rescue Referee One was signed in on another tab at the time, and the avatar shows only the first letter, `templates/base.html:61`), not a bug for hosts. The speaker did check the tooltip and believed he was on the main account (1:33:55 to 1:33:57), so server logs from 13 Oct around 23:07 CEST should confirm it before AUTH-01 is closed. Either way, the page should say who is signed in and what was missing: there is no `templates/403.html`, only `403_csrf.html`.

| Editor on venue create | Host on venue create |
|---|---|
| ![before: EDITOR member on SIR venue create, bare 403](../../design-review-2026-10/access-matrix-roles/access-before-editor-venue-forbidden.png) | ![before: HOST member on the same URL, the form loads](../../design-review-2026-10/access-matrix-roles/access-before-host-venue-create.png) |

## Current matrix (main, 727d055)

Compact view. The full table with a gate and source for every row is in [Appendix A](#appendix-a-full-current-matrix).

**Legend.** ✓ view and change · R read only · R* read only while the tournament is public (else 404) · ✗ no access (anonymous: login redirect; signed in: 403) · — not implemented · ≠ soccer and rescue disagree · (n) note in Appendix A. *Host* includes site admins and region admins of the tournament's region, who pass every check (`core/scopes.py:51-63`). *Referee* is a linked soccer `Referee` with no membership; *Reviewer* a `RescueDocumentReviewer` grant with no membership.

| Capability | Host | Editor | Referee | Reviewer | Team link | Signed in, no role | Anon | ≠ |
|---|---|---|---|---|---|---|---|---|
| Setup: settings, leagues, stages, teams, venues, referees | ✓ | R | R* | R* | ✗ | R* | R* | |
| Rescue rounds and fields | ✓ | ✗ (1) | ✗ | ✗ | ✗ | ✗ | ✗ | ≠ |
| Soccer fixtures, Swiss, auto-place | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ≠ |
| Rescue schedule generator, run list | ✓ | ✓ | R* (3) | R* (3) | ✗ | R* (3) | R* (3) | ≠ |
| Rescue maps incl. drafts (view, PDF) | ✓ | ✓ | R* (5) | R* (5) | ✗ | R* (5) | R* (5) | |
| Soccer score, own match | ✓ | ✓ | ✓ assigned (4) | ✗ | ✗ | ✗ | ✗ | ≠ |
| Rescue run edit, Judge, technical challenge | ✓ | ✓ | ✗ (4) | ✗ | ✗ | ✗ | ✗ | ≠ |
| Rescue ranking, not disclosed | R | R | ✗ (8) | ✗ | ✗ | ✗ | ✗ | ≠ |
| Document and review setup | ✓ | ✗ (6) | ✗ | ✗ (7) | ✗ | ✗ | ✗ | |
| Review queue and form | ✓ | ✗ | ✗ | ✓ own league, no link (7) | ✗ | ✗ | ✗ | |
| Team PII; mail | ✓ | R; ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | |
| "My matches" | if also referee | if also referee | soccer only (2) | if also referee | ✗ | ✗ | ✗ | ≠ |
| Team portal | via "Open portal" | ✗ | ✗ | ✗ | ✓ own (also private) | ✗ | ✗ | ≠ |
| Memberships, users, regions | Django admin only (site admin) | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | |
| Request to organize (organizer request) | — | — | — | — | — | — | — | |
| Join as referee (join code, volunteer request) | — | — | — | — | — | — | — | |

![before: the reviewer's sidebar has "My matches" and no reviews entry](../../design-review-2026-10/access-matrix-roles/access-before-reviewer-sidebar.png)

![before: the review queue renders for the reviewer, but only when its URL is pasted](../../design-review-2026-10/access-matrix-roles/access-before-reviewer-queue-by-url.png)

## Proposed design

Assumes the suggested defaults. Dependencies are marked inline.

### Roles

| Role | Data (proposed) | Scope | Granted by | Basis |
|---|---|---|---|---|
| Site admin | `User.is_superuser` | everything | Django admin | unchanged |
| Region admin | `RegionAdmin` | tournaments in the region | site admin | unchanged |
| Host | `TournamentMembership(role=HOST)` | whole tournament, incl. accounts | creator (D-AUTH-07-1 = A); other hosts in the users panel | 09-30; M (1:42:41) |
| Admin ("committee member") | `LeagueMembership(role=ADMIN)`, one league or one sport | that league or sport | host, users panel | 09-30; sport scope M (1:42:06), D-AUTH-02-1 = D |
| Judge ("scorekeeper", replaces EDITOR) | `LeagueMembership(role=JUDGE)` | that league or sport, scoring only | host; admin within own scope (P) | 09-30; D-ACCESS-00-1 = C |
| Field tablet | device `User` + `JUDGE` grant | its sport or leagues | host or admin | D-AUTH-05-1 = C |
| Referee | `Referee.user` + `MatchReferee` / `RescueRunReferee` | own assignments | host or admin; join code; approved volunteer request; later other volunteer roles (D-AUTH-02-2) | M (1:11:00); D-RES-01-1 = A |
| View-only member (proposed) | `TournamentMembership(role=REFEREE)` | sees the tournament, even when private; no internal data | created on join code, host link or approved volunteer request; removed by the host | P; D-ACCESS-03-1 = A |
| Document reviewer | `RescueDocumentReviewer(user, league)` | assigned league's documents | host or admin of that league | unchanged (09-30 non-goal) |
| Team | rescue `access_token` link | own team | created with the team | unchanged; email sign-in is D-AUTH-10-1 |
| Public / signed in with no role | none | public tournaments | `is_public` | unchanged |

Hosts manage all staff accounts (09-30). One change from the 09-30 non-goal, from the meeting at 1:52:51: an admin may grant `JUDGE`, referee and reviewer roles **within their own scope**, but never `ADMIN` or `HOST`. How volunteer roles map onto these is D-AUTH-02-2 ([2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)).

### Data model

The 09-30 `LeagueMembership`, extended for D-AUTH-02-1 = D:

```python
class LeagueMembership(models.Model):  # name open, e.g. StaffGrant
    class Role(models.TextChoices):
        ADMIN = "admin", "Administrator"
        JUDGE = "judge", "Judge"

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE)
    league = models.ForeignKey(League, null=True, blank=True, on_delete=models.CASCADE)
    sport = models.CharField(max_length=16, choices=League.Type.choices, blank=True)
    role = models.CharField(max_length=16, choices=Role.choices)
    # constraints: exactly one of (league, sport) set; league.tournament == tournament;
    # unique (user, league) and unique (user, tournament, sport)
```

Other changes:
- `TournamentMembership.Role` keeps `HOST` and gains a view-only `REFEREE` once the 09-30 migration has removed `EDITOR` (D-ACCESS-03-1 = A). `REFEREE` grants visibility only: no capability in the registry is satisfied by it.
- `RescueRunReferee(run, referee)` with the same active-referee rule as `MatchReferee` (D-AUTH-04-2 = B).
- A device flag on `User` for tablet accounts, and a one-time pairing code (D-AUTH-05-1 = C).
- `TournamentCreateView` always creates the creator's HOST row (D-AUTH-07-1 = A).

### Building blocks

Planned elsewhere, and used by this design as given:
- **Join code + QR.** A rotatable per-tournament code with `/join/<code>/` pages, and a shared server-side QR renderer. Tablet pairing (D-AUTH-05-1 = C) reuses the same pattern.
- **Volunteer request.** A public sign-up to referee that a host approves or denies. Where volunteers come from overall is D-AUTH-11-2 ([2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)).
- **Organizer request.** A signed-in non-admin asks to run a tournament in a region. A region admin approves it, and the requester becomes host.
- **View-only REFEREE membership.** A tournament membership role that grants visibility only (D-ACCESS-03-1 = A). The join code, a host linking a referee to a login, and an approved volunteer request all create it.

### Scope helpers and the capability registry

The 09-30 helpers stay the predicates: `leagues_judgeable_by`, `leagues_administerable_by`, `can_judge_league`, `can_administer_league`. They now also read sport-wide grants. New ones: `can_judge_run` (judge of the league, or the assigned referee, if D-RES-01-1 = A), and `tournaments_visible_to`, which keeps admitting memberships (`HOST` and view-only `REFEREE`, D-ACCESS-03-1 = A) and also admits staff and reviewer grants, so the three one-off overrides go away.

On top sits `core/capabilities.py` (D-ACCESS-01-1 = A). Sketch:

```python
@dataclass(frozen=True)
class Capability:
    name: str            # "rescue.run.judge"
    scope: Scope         # TOURNAMENT | SPORT | LEAGUE | OBJECT
    check: Callable      # a predicate from core/scopes.py
    public_read: bool = False   # readable by anyone who can see the tournament

CAPABILITIES = {c.name: c for c in [
    Capability("tournament.settings.edit", TOURNAMENT, can_edit_tournament),
    Capability("tournament.members.manage", TOURNAMENT, can_manage_members),
    Capability("league.configure", LEAGUE, can_administer_league),
    Capability("league.schedule.edit", LEAGUE, can_administer_league),  # D-ACCESS-05-1
    Capability("league.results.enter", LEAGUE, can_judge_league),
    Capability("soccer.match.score", OBJECT, can_edit_match),
    Capability("rescue.run.judge", OBJECT, can_judge_run),               # D-RES-01-1
    Capability("rescue.map.view_unplayed", LEAGUE, can_judge_league),    # D-ACCESS-00-3
    Capability("rescue.ranking.view_undisclosed", LEAGUE, can_judge_league),
    Capability("rescue.documents.review", LEAGUE, is_reviewer_or_admin),
    ...
]}
```

Every view declares what it needs, per HTTP method where GET and POST differ, through one mixin, for example `required = {"GET": "rescue.map.view", "POST": "rescue.map.edit"}`. The checks hand-written inside `post()` (`rescue/views.py:416,485,792,1045,1192`) go away, so cross-cutting rules (the archive lock of PR #213, the 403 page) apply to every write. `PublicOrMemberMixin`, `EditorRequiredMixin` and `HostRequiredMixin` become thin aliases during migration and are then removed. Templates ask the same registry: `{% can "rescue.run.judge" run as ok %}`. The sidebar flags in `core/context_processors.py:76-96` are computed from it, which removes the second copy of the role logic (09-30 "Navigation"). A management command renders the registry as `docs/access-matrix.md`; CI fails when the committed copy is stale. This replaces §10.3 of the v1 spec.

### What each role sees (D-ACCESS-00-3 = C, D-ACCESS-03-1 = A)

- **Seeing the tournament** and **seeing internal data** are separate capabilities. "Has any membership" means only "may see the tournament"; it never opens internal data. This is the guard that makes the view-only `REFEREE` membership safe.
- A referee, tablet or reviewer on a **private** tournament can open the tournament, their own pages ("My schedule", "My reviews", the assigned match or run) and their sport's schedule, and gets 404 or 403 on internal data.
- Internal data means: maps of unplayed runs, undisclosed rankings, internal schedules and planning data, the full run list with scores before publication, team PII, referee availability. Each has a named capability held by host, admin and (read-only) judge, never by a view-only member.
- Each role's sidebar links to every capability it holds, and no page shows a role a link that returns 403 or 404 for it (ACCESS-04). The tree itself is [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).

### Target matrix

**Markers.** **S** = from the 2026-09-30 spec. **M** = decided in the meeting. **P** = this spec's proposal. **?** = open, with the decision id. *Admin* and *Judge* cells mean "within their league or sport"; outside it they are treated as signed-in users with no role.

| Capability | Host | Admin | Judge | Referee | Tablet | Reviewer | Team | Public |
|---|---|---|---|---|---|---|---|---|
| Users panel: staff accounts and roles | ✓ S, M (1:42:41) | grant Judge/referee/reviewer in scope P (M 1:52:51) | ✗ S | ✗ | ✗ | ✗ | ✗ | ✗ |
| Tournament settings, visibility, delete | ✓ S | ✗ ? D-ACCESS-00-2 | ✗ | ✗ | ✗ | ✗ | ✗ | public page |
| Create a league in own sport | ✓ | ✓ ? D-AUTH-02-1, D-ACCESS-00-2 | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| League config, stages, teams | ✓ S | ✓ S, M (1:42:06) | R P | ✗ | ✗ | ✗ | ✗ | names R* |
| Referees, venues, rescue rounds/fields of own sport | ✓ | ✓ ? D-ACCESS-00-2, D-RES-12-2 | R P | ✗ | ✗ | ✗ | ✗ | ✗ |
| Shared venues; mail to everyone | ✓ | ✗ P; mail own sport's teams ? D-ACCESS-00-2 | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| Team PII | ✓ | ✓ P | ✗ P (today R) | ✗ | ✗ | ✗ | own ? D-AUTH-10-1 | ✗ |
| Generate or change schedule; assign referees | ✓ | ✓ S | ✗ ? D-ACCESS-05-1 | ✗ | ✗ | ✗ | ✗ | ✗ |
| See the schedule | ✓ | ✓ | R | own M (1:11:22); sport ? D-ACCESS-00-3 | own sport P | ✗ P | own (PUB-06) | published (PUB-04) |
| Enter scores (match, run, judge, TC) | ✓ S | ✓ S | ✓ S | assigned only ? D-RES-01-1 | ✓ ? D-AUTH-05-1 | ✗ | ✗ M (49:40) | ✗ M (49:40) |
| Change signed results; reopen matches | ✓ | ✓ P | ✗ P | ✗ | ✗ | ✗ | ✗ | ✗ |
| Rescue maps before the run | ✓ | ✓ | R P | own runs P | own runs P | ✗ | ✗ M (47:52) | ✗ M (47:52) |
| Document and review setup | ✓ | ✓ P | ✗ | ✗ | ✗ | ✗ | submit own | ✗ |
| Review documents | ✓ | ✓ P | ✗ | ✗ | ✗ | assigned, via "My reviews" M (1:05:57) | ✗ | ✗ |
| Rankings before disclosure | ✓ | ✓ P | R P | ✗ ? D-ACCESS-00-3 | ✗ | ✗ | ✗ | ✗ |
| Published scores, rankings, display | ✓ chooses (PUB-11) | R | R | R | R | R | R | R* M (49:40) |
| "My schedule" / "My reviews" | if assigned | if assigned | if assigned | ✓ M (1:11:00) | — | ✓ M (1:05:57) | — | — |
| Platform: regions, region admins, short links | site admin only | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| Request to organize a tournament (organizer request) | submit P | submit P | submit P | submit P | ✗ P | submit P | ✗ | signed in: submit P |
| Join as referee: join code; volunteer request | code: enable, rotate, disable; decide requests P | decide requests in scope P (M 1:52:51) | join P | — | ✗ P | join P | ✗ | signed in: join P |

Organizer requests are decided by a region admin of the requested region or a site admin; approving one creates the tournament and the requester's HOST row (D-AUTH-07-1 = A). Joining with the code, or having a volunteer request approved, creates the linked `Referee` and the view-only `REFEREE` membership (D-ACCESS-03-1 = A). Volunteer requests are open only while the tournament is public.

### Sport-scoped rules (D-ACCESS-00-2 = B)

| Object | Owner today | Who may change it |
|---|---|---|
| Tournament settings, visibility, archive, delete | tournament | host |
| Users panel | tournament | host; admins grant Judge/referee/reviewer in scope |
| League (create in own sport, edit, delete) | league | host; admin of that league or sport |
| Stages, schedules, teams, team import | league | host; admin of that league or sport |
| Referee | tournament, with league eligibility | host; admin, for eligibility in their leagues only |
| Soccer venue | tournament, with `leagues` (empty = any) | host; admin if every listed league is in their scope; empty or cross-sport = host |
| Rescue rounds, fields | tournament (D-RES-12-2 may move them) | host; rescue admin (sport-wide) |
| Mail | tournament | host to all; admin to their sport's teams (P) |

### Users panel (AUTH-03, D-AUTH-03-1 = C)

There is no mockup yet; the layout below is a proposal. A standing page **Tournament setup › Users & roles**, gated by `tournament.members.manage`, linked from the setup wizard (SETUP-04).

- **People with access**: one row per person, with email, role, scope ("All Rescue leagues", "RL, RLE"), and source: direct; inherited (site admin or region admin, read-only); referee link; view-only membership (join code, host link or approved volunteer request); reviewer grant (linked to the per-league reviewer page). Change and revoke actions; a revoke takes effect on the next request (09-30). Removing a view-only membership is how the host revokes a participant's visibility (sub-question under D-ACCESS-03-1).
- **Add a person**: email, role (Host, Admin, Judge), scope (one sport, or pick leagues). Creates a passwordless user if needed and sends a sign-in link (AUTH-03). Duplicate grants are refused by the constraint and the form (09-30).
- **Tablets** (D-AUTH-05-1 = C): add a tablet with a name and a scope; "Pair" shows a one-time, join-code-style QR code to scan on the device; "Revoke".
- Admins see the same page filtered to their scope and can add Judges, referees and reviewers only.
- Look at CatiGoal's equivalent screen before building it (1:43:07).

### Rescue run assignment (RES-01, D-RES-01-1 = A, D-AUTH-04-2 = B)

`RescueRunReferee(run, referee)` with referees limited to those eligible for the run's league. Hosts and admins assign by hand or in bulk per field and round. `can_judge_run(user, run)` is `can_judge_league(user, run.league)` or "active referee linked to `user` and assigned to `run`". The Judge views and the run list's Edit/Judge buttons use `rescue.run.judge`. "My matches" becomes "My schedule" (label coordinated with NAV-02) and reads both assignment kinds from one function in `core/schedule.py`. The Judge screen itself is RES-02 ([2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)).

### Tests (ACCESS-02)

- One parametrized test enumerates every URL pattern from the resolver (`core/tests/test_sidebar.py:9,149` already walks it). Kwargs come from a fixture tournament with one of everything (soccer league, stage, match, venue, referee; rescue Line stage with a Ready and a Draft map, a run, a technical challenge stage, a review grant, a cabinet file, a team portal). For each role it asserts the GET and POST status (200, login redirect, 403, 404) on a public **and** a private tournament.
- Expected statuses come from the registry, so the test is the matrix. A route with no declared capability, or a token URL not on an explicit allow-list, fails the build.
- `CALLER_KINDS` (`tests/helpers.py:43-54`) gains: linked referee, assigned referee (match and run), view-only `REFEREE` member, reviewer, team token, admin and judge (league and sport scope), tablet.
- The guard as a test: a view-only member gets 404 or 403 on every internal-data capability, on a public and a private tournament.
- The two tests that pin public rescue reads (`rescue/tests/test_map_editor_polish.py:216`, `rescue/tests/test_views.py:1150`) are inverted together with PUB-01/PUB-02.
- The 09-30 scope, navigation, migration and revocation tests apply unchanged, plus: a sport-wide grant covers a league created later; an admin cannot grant `ADMIN`.

## Implementation plan

Ready now (no decision needed):
1. **AUTH-01: 403 page and account display.** Add `templates/403.html` that names the signed-in account and what the page needs; show the full email in the account row. Check the 13 Oct server logs. Size S.
2. **ACCESS-03 (part): stop "any membership" from opening undisclosed rankings.** Replace the membership check in `_can_view_ranking` (`rescue/views.py:1155`) with `can_enter_results`. Same behaviour on `main` today. It is a prerequisite for the view-only `REFEREE` role (D-ACCESS-03-1 = A): any membership check would leak to view-only roles. Size S.
3. **ACCESS-01 (prep): one copy of the role logic.** `core/context_processors.py:76-96` calls `core/scopes.py` instead of recomputing host and editor. Size S.
4. **ACCESS-02 (part): today's matrix as a test.** Add the missing caller kinds and a URL × role snapshot test that records current statuses, including rescue. Size M.

Then, in order:
5. **ACCESS-01: capability registry and mixin.** Waits on D-ACCESS-01-1. Size L.
6. **AUTH-02: league and sport grants (09-30 spec, extended).** `LeagueMembership`, EDITOR → JUDGE migration (membership roles are then `HOST` plus the view-only `REFEREE`, with everything else a league or sport grant), `LeagueJudgeRequiredMixin` / `LeagueAdminRequiredMixin` as registry entries, sport-scoped rules. Waits on D-ACCESS-00-1, D-AUTH-02-1, D-ACCESS-00-2, D-ACCESS-05-1. Size L.
7. **ACCESS-03: visibility vs internal data.** One visibility predicate, named internal-data capabilities, overrides removed, and the view-only `REFEREE` membership created on host link, join code and approved volunteer request (if A). If A is accepted, close `origin/fix/referee-private-tournament-visibility` (c8b08e1); if B, it is the starting point. Waits on D-ACCESS-03-1, D-ACCESS-00-3. Item 2 lands before anything creates a `REFEREE` row. Size M.
8. **AUTH-07 (roster) + creator HOST row.** Rosters read memberships by role, so each decides whether view-only members appear. Waits on D-AUTH-07-1. Size S.
9. **AUTH-03: users panel.** After 6. Waits on D-AUTH-03-1. Size M.
10. **AUTH-05: tablet accounts.** Pairing reuses the join-code-style QR and the shared QR renderer. After 9. Waits on D-AUTH-05-1. Size M.
11. **RES-01: rescue run assignment and "My schedule".** After 6. Waits on D-RES-01-1, D-AUTH-04-2. Size L.
12. **ACCESS-04: links and buttons follow capabilities** (absorbs NAV-15). After 5. Size M.
13. **ACCESS-05: align the ≠ rows** or mark them as intended in the registry. After 6 and 11. Size M.
14. **ACCESS-02: the full URL × role test from the registry**, replacing the snapshot from 4; plus the generated `docs/access-matrix.md`. After 5. Size M.

## Out of scope / handled elsewhere

- Navigation tree, sport focus (D-NAV-10-1), "My schedule" label: [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- What "disclosed" covers (D-PUB-03-1), public map and run reads (PUB-01/02), public pages: [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`). D-ACCESS-05-2 is D-PUB-00-2 there.
- Rescue rounds and fields scope (D-RES-12-2), the Judge screen (RES-02): [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`).
- "My reviews" (RDOC-06), reviewer setup flow and labels, where reviewers come from (D-AUTH-07-2; rest of AUTH-07): [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
- Volunteer roles vs permission roles (D-AUTH-02-2), volunteer import and SSO (AUTH-11/12), team portal sign-in (AUTH-10): [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`).
- Setup wizard step for users (SETUP-04): [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).
- GitHub: #9 (scope functions, closed), #59 (referee peer onboarding), #77 and PR #215 (dead ends), #130 (earlier 403, closed), #189 (volunteer manager), #206 (mentor across teams), PR #209 (shared venues), PR #213 (archive lock: misses rescue `post()` checks until ACCESS-01).

## Appendix A: full current matrix

From the ACCESS-00 inventory in the meeting's issue drafts, checked against `main` (727d055). There are 165 routes; their gates are 82 host, 23 editor, 26 public-or-member, 7 team token, 5 match-edit, 3 reviewer-or-host, 3 region admin, 4 site admin, 1 login-only, 11 token or auth URLs. Legend as above.

Platform: create a tournament (site admin any region, region admin own region; `core/mixins.py:132`; anyone else gets a 403, and there is no organizer request yet); CatiGoal import (same, `core/views/catigoal_import.py:80,123`); regions, region admins, users and memberships (site admin in Django admin only, `core/admin.py:50,62,94`); short links (site admin, `core/shorturl.py:92-109`).

| Capability | Host | Editor | Referee | Reviewer | Team | User | Anon | ≠ | Gate · source |
|---|---|---|---|---|---|---|---|---|---|
| Dashboard; settings, visibility, delete | ✓ | R | R* | R* | ✗ | R* | R* | | `core/views/tournament.py:45`; host `:86,105,119` |
| Leagues list/detail; create/edit/delete | ✓ | R | R* | R* | ✗ | R* | R* | | `core/views/league.py:134,175` / `:157,232,240,280` |
| Soccer stages and entries | ✓ | R | R* | R* | ✗ | R* | R* | | `core/views/stage.py:62-215`; `core/views/stage_entry.py:58,76` |
| Rescue stages; stage hub | ✓ | R | R* | R* | ✗ | R* | R* | | `rescue/views.py:251` / `:291` |
| Teams and rosters; create/edit/delete | ✓ | R | R* | R* | ✗ | R* | R* | | `core/views/team.py:27,35` / `:55-87` |
| Team PII | ✓ | R | ✗ | ✗ | ✗ | ✗ | ✗ | | `core/views/team.py:15-24` |
| Team CSV import | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `core/views/team_import.py:28,96` |
| Soccer venues and availability | ✓ | R | R* | R* | ✗ | R* | R* | ≠ | `core/views/venue.py:35,43` / `:53,90,115` |
| Rescue fields and rounds | ✓ | ✗ (1) | ✗ | ✗ | ✗ | ✗ | ✗ | ≠ | `rescue/views.py:161,182,194,215` |
| Referees list/detail; create/edit | ✓ | R | R* | R* | ✗ | R* | R* | | `core/views/referee.py:41,55,99` / `:116-151` |
| Referee availability | ✓ | R | R own | ✗ | ✗ | ✗ | ✗ | | `core/views/referee.py:67-68,181-225` |
| Link a referee to a login | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `core/forms/referee.py:25-69,108-117` |
| Join as referee (join code, volunteer request) | — | — | — | — | — | — | — | | not on `main` (planned building blocks) |
| "My matches" | if referee | if referee | ✓ soccer only (2) | if referee | ✗ | ✗ | ✗ | ≠ | `core/views/referee.py:104-114`; `core/schedule.py:15` |
| Soccer fixtures, Swiss, auto-place, advance | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ≠ | `core/actions.py:74,135`; `soccer/views/advance.py:146,155` |
| Soccer stage progress | ✓ | R | ✗ | ✗ | ✗ | ✗ | ✗ | | `soccer/views/progress.py:86` |
| Assign referees to a soccer match | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `soccer/views/match_edit.py:258-262` |
| Rescue schedule generator, CSV import | ✓ | ✓ | R* (3) | R* (3) | ✗ | R* (3) | R* (3) | ≠ | GET `rescue/views.py:749`; POST `:790-793` |
| Rescue run list; bulk delete | ✓ | ✓ | R* (3) | R* (3) | ✗ | R* (3) | R* (3) | | GET `rescue/views.py:981`; POST `:1040-1046` |
| Assign referees to a rescue run | — | — | — | — | — | — | — | ≠ | `rescue/models.py:206-270` |
| Soccer results grid, jump-to | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | | `soccer/views/results_entry.py:33,47,151` |
| Soccer single-match result | ✓ | ✓ | ✓ assigned (4) | ✗ | ✗ | ✗ | ✗ | ≠ | `soccer/views/match_edit.py:84-95`; `soccer/permissions.py:7-16` |
| Soccer referee-app token | ✓ | ✓ | ✓ assigned | ✗ | ✗ | ✗ | ✗ | | `soccer/views/match_edit.py:367,390`; `soccer/api/auth.py:11-37` |
| Reopen a finished soccer match | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `soccer/views/match_edit.py:305` |
| Rescue run edit | ✓ | ✓ not signed | ✗ (4) | ✗ | ✗ | ✗ | ✗ | ≠ | `rescue/views.py:1066-1087` |
| Rescue Judge (Line, Maze, Simulation) | ✓ | ✓ | ✗ (4) | ✗ | ✗ | ✗ | ✗ | ≠ | `rescue/judging_line.py:209`; `rescue/judging_maze.py:130`; `rescue/judging_simulation.py:84` |
| Rescue technical challenge scores | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ≠ | `rescue/technical_challenge.py:149` |
| Soccer robot inspection | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | | `soccer/views/inspection.py:62,87-429` |
| Maps, map editor, JSON, PDF (drafts included) | ✓ | ✓ | R* (5) | R* (5) | ✗ | R* (5) | R* (5) | | `rescue/views.py:395,458,545,711` |
| Create, save, import, delete maps | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | | `rescue/views.py:416,435,485,572,627` |
| Document config, team links, submissions | ✓ | ✗ (6) | ✗ | ✗ (7) | ✗ | ✗ | ✗ | | `rescue/documents.py:546,604,652` |
| Review config, roster, assignments, status | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `rescue/review.py:349,423,563,751` |
| Review queue, form, files | ✓ | ✗ (6) | ✗ | ✓ own league (7) | ✗ | ✗ | ✗ | | `rescue/review.py:880-922,979,1035,1190` |
| Submit own documents | via portal | ✗ | ✗ | ✗ | ✓ | ✗ | ✗ | | `rescue/documents.py:899,990` |
| Surveys / cabinet / reservations | ✓ | ✗ | ✗ | ✗ | ✓ own | ✗ | ✗ | | `rescue/surveys.py:355-501,639`; `rescue/cabinet.py:189-364`; `rescue/reservations.py:326-520` |
| Soccer standings (always public) | R | R | R* | R* | ✗ | R* | R* | ≠ | `soccer/views/standings.py:41,56` |
| Rescue ranking, disclosed | R | R | R* | R* | ✗ | R* | R* | ≠ | `rescue/views.py:1149-1150` |
| Rescue ranking, not disclosed | R | R | ✗ (8) | ✗ | ✗ | ✗ | ✗ | ≠ | `rescue/views.py:1145-1158,1209` |
| Ranking settings, disclose switch | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `rescue/views.py:1190-1193` |
| Soccer "next matches" display / rescue display | R / — | R / — | R* / — | R* / — | ✗ | R* / — | R* / — | ≠ | `soccer/views/display.py:61,85` |
| Team portal home | "Open portal" | ✗ | ✗ | ✗ | ✓ also private | ✗ | ✗ | ≠ | `rescue/portal.py:43-67` |
| Mail: compose, log, templates | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | | `core/mail_views.py:192-420` |

Notes:
1. An editor can generate a rescue schedule, which uses fields and rounds, but cannot open those pages. Soccer venues are the other way round.
2. "My matches" lists soccer assignments only, and 404s on a private tournament for a referee with no membership, although the same referee can open their assigned match (`soccer/views/match_edit.py:87`).
3. GET is open to anyone who can see the tournament; only POST is checked inside the view. Two tests assert this on purpose.
4. In soccer an assigned referee scores from their own account. Rescue has no assignment, so the run list hides Edit and Judge (`templates/rescue/run_overview.html:92-100`) and the Judge URL returns 403.
5. As 3: the editor shows Save to everyone (`templates/rescue/map_editor.html:54`), and the PDF includes drafts (`rescue/views.py:729`).
6. Editors enter every score but cannot see documents or reviews without a reviewer grant.
7. A reviewer may use the queue but not the Documents hub, the only place it is linked from (`templates/rescue/document_admin.html:58`); the sidebar has no reviews entry (`templates/_sidebar.html:43-47`).
8. "Not disclosed" admits any membership (`rescue/views.py:1155`). Harmless on `main`, where every membership is HOST or EDITOR. Any membership check like this would leak to view-only roles such as the proposed `REFEREE` membership (D-ACCESS-03-1), so it is replaced first (plan item 2).
