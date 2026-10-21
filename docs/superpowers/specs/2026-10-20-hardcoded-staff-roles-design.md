# Hardcoded staff roles

**Status:** implemented on `feat/staff-roles`, for discussion
**Date:** 2026-10-20
**Issues:** #235 (matrix and roles), #238 (capability registry), #241 (links follow access), #242 (soccer vs rescue), #245 (users panel), #280 (hardcoded, sport-scoped roles)
**Builds on:** `2026-09-30-league-scoped-access-navigation-design.md`, the access-roles design notes on `docs/spec-access-roles`, PR #338 (403 page, editor-only rescue tools) and PR #336 (My reviews), both merged into this branch.

## Idea

Roles are fixed in code (`core/roles.py`); a host cannot invent one. Every view guards on a **capability** (`core.roles.Cap`), never on a role name, so the access matrix lives in one file. Each staff role belongs to one sport (shown as "League: Rescue / Soccer" in the panel). **Committees and the document reviewer** (`Role.whole_sport`) are granted for the whole sport only. Other **rescue** roles are granted for all of rescue or one **sub-league**: Line (incl. Line Entry), Maze (incl. Maze Entry) or Simulation, from `RescueLeagueConfig.subleague` (`StaffGrant.subleague`), labelled with the short names of its leagues ("RL, RLE · Rescue Line"); never for a single rescue league, to keep the scope list short. Other **soccer** roles are granted for all of soccer or one league (`StaffGrant.league`). All scopes also cover leagues created later.

Who holds what:

| Holder | Data | Capabilities |
|---|---|---|
| Site admin, region admin, host | unchanged | everything, every sport |
| Staff role | `StaffGrant(user, tournament, role, league? / subleague?)` | the role's capabilities in its scope |
| Document reviewer | `StaffGrant(role="rescue.reviewer")` for all of rescue, mirrored into per-league `rescue.RescueDocumentReviewer` rows (`rescue.documents.sync_reviewer_rows`, also on league creation) | review queue across every rescue league (My reviews); assignments hang off the per-league row |
| Referee | `soccer.Referee.user` + `MatchReferee` | assigned matches, unchanged |

**The tournament-wide EDITOR membership is removed** (D-ACCESS-00-1, option C). Migration `core/0026_remove_editor_membership` turns every EDITOR into a sport-wide Rescue judge plus a sport-wide Scorekeeper and deletes the row; it is one-way. Rights an editor had beyond scoring (rescue maps and schedules, team contacts, inspection) must be granted with the matching role. `TournamentMembership` now only holds hosts.

Any staff grant, reviewer grant or referee link makes a private tournament visible (D-ACCESS-03-1 option B: derived from links and grants, no extra membership row); internal pages still need their capability.

## Roles

### Rescue

| Role | Can |
|---|---|
| Rescue committee | everything in rescue: league setup, schedules, maps, documents and reviews, cabinet, reservations, surveys (`rescue.team_services`), results incl. signed runs, undisclosed rankings; grants the other rescue roles. Cabinet shows only rescue folders; surveys must target rescue leagues or teams (untargeted or soccer-targeted surveys stay host-only); team-portal previews skip the deadline gates like a host's |
| Rescue judge | score runs (run edit, Line/Maze/Simulation judge, technical challenge); see the run list. No map or field pages: the judge screen shows the run's map |
| Field builder | **read-only finished maps** (list, map view, JSON, PDF without drafts); drafts 404; rounds, fields and schedule read |
| Map designer | create, edit, import, delete maps incl. drafts |
| Document reviewer | the review queue and form (My reviews) in every rescue league; the per-league Reviewers page can still add a reviewer for one league |

### Soccer

| Role | Can |
|---|---|
| Soccer committee | everything in soccer: league setup, fixtures/Swiss/auto-place/advance, referees, inspection, results incl. reopening matches; grants the other soccer roles |
| Scorekeeper | results desk: enter unsigned results for every match of the scope; stage progress |
| Referee coordinator | referee roster and availability; assign/remove referees on matches |
| Robot inspector | inspection desk only: dashboard, scan, robot checks, modules, photos |

Host-only stays: tournament settings, visibility and delete, league create/reorder, mail, shared fields (venues), map Save-As into another tournament, soccer cabinet folders, and surveys that are untargeted or target soccer teams.

## Granting (Users & roles panel)

`/t/<slug>/staff/`, linked in the sidebar for anyone holding `staff.grant`.

- Hosts and admins grant every role in any scope, and can add or remove hosts.
- A committee member (always sport-wide) grants the **non-committee** roles of their own sport in any scope of that sport, and revokes those roles wherever they apply (even for a sub-league that has no league left). Committee and reviewer grants are whole-sport only, enforced by a database constraint.
- Tournament-wide objects (rescue rounds and fields, the soccer referee roster) are changed only with a **sport-wide** grant (`CapabilityRequiredMixin.tournament_wide_caps`); e.g. a one-league referee coordinator reads the roster but cannot change what other leagues use.
- The grant form picks from accounts already working in this tournament or another tournament of its region, or takes any email ("Someone else"). One account can hold several roles (e.g. judge and document reviewer); its capabilities are the union.
- A new email gets a passwordless account (`core.views.auth._get_or_create_user`) and a mail naming the role and linking the sign-in page. Login links stay bound to the browser that requested them, so the mail cannot sign them in directly.
- The reviewer roster (Documents → Reviewers) also lists inherited site/region admins and rescue role holders, and links here to add a reviewer by email. A reviewer grant is mirrored into `RescueDocumentReviewer` rows (one per rescue league, `via_grant=True`) so review assignments keep a row to hang off; revoking the grant deletes only those rows, never a row a host added by hand.
- The panel also lists every grant with its scope and who granted it (people by email only), filterable by text, league (Rescue/Soccer) and role, and the role catalogue generated from `core/roles.py`.

## Focus mode (what a role holder sees)

Anyone with a staff role, a reviewer grant or a referee link, but no host rights, gets a **focused** navigation (`nav_focus` in `core/context_processors.py`): only the pages their roles need.

- Sidebar: Dashboard, then Leagues (only with league setup), Teams (setup or team contacts), Rescue (any rescue work), Referees (referee managers), Users & roles, Enter results, My matches, My reviews, each only when the role needs it.
- League tree and the dashboard's "Your leagues": only leagues the role works in (`core.roles.WORK_CAPS`; reviewing alone does not count). The league page is linked only with setup or schedule rights; stages only when the role has a page there (rescue maps/runs/scoring, technical challenge scoring, soccer progress).
- Pages: the rescue landing lists only the role's leagues and cards; public links such as Standings, Fields or Ranking are hidden unless the role needs them.

Hosts, admins and public visitors keep the full navigation. Focus mode hides links; public pages of a public tournament can still be opened by URL.

## Code map

- `core/roles.py`: `Sport`, `Cap`, `CAP_LABELS`, `ROLES`, `RESCUE_GROUPS`.
- `core/scopes.py`: `StaffSnapshot`/`staff_snapshot` (one load per request), `can`, `leagues_with`, `grantable_scopes`, `can_revoke_role`.
- `core/mixins.py`: `CapabilityRequiredMixin` (`required_caps = Cap.X` or `{"GET": …, "POST": …}`; checks in `self.league`, else `capability_sport`), `self.staff`, and `caps` in every scoped template context (`{% if "rescue.maps.edit" in caps %}`).
- `core/context_processors.py`: sidebar links from per-league capabilities.

## Tests

- `core/tests/test_role_link_crawl.py`: per role, follows every tournament link two levels deep from the dashboard and fails on any 403, 404 or login bounce.

## Open points

- Tablet accounts (#281) and rescue run assignment for referees (#296) are not covered.
- A full URL × role status matrix generated from the registry (#239); the crawl test covers links only.
- Whether committee members may create leagues of their own sport (D-ACCESS-00-2).
