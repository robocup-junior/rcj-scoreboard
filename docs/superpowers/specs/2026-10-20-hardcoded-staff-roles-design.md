# Hardcoded staff roles

**Status:** implemented on `feat/staff-roles`, for discussion
**Date:** 2026-10-20
**Issues:** #235 (matrix and roles), #238 (capability registry), #241 (links follow access), #242 (soccer vs rescue), #245 (users panel), #280 (hardcoded, sport-scoped roles)
**Builds on:** `2026-09-30-league-scoped-access-navigation-design.md`, the access-roles design notes on `docs/spec-access-roles`, PR #338 (403 page, editor-only rescue tools) and PR #336 (My reviews), both merged into this branch.

## Idea

Roles are fixed in code (`core/roles.py`); a host cannot invent one. Every view guards on a **capability** (`core.roles.Cap`), never on a role name, so the access matrix lives in one file. Each staff role belongs to one sport (shown as "League: Rescue / Soccer" in the panel) and every grant covers that whole sport, including leagues created later.

Who holds what:

| Holder | Data | Capabilities |
|---|---|---|
| Site admin, region admin, host | unchanged | everything, every sport |
| Staff role | `StaffGrant(user, tournament, role)`, unique per user, tournament and role | the role's capabilities in its whole sport |
| Document reviewer | `StaffGrant(role="rescue.reviewer")` for all of rescue, mirrored into per-league `rescue.RescueDocumentReviewer` rows (`rescue.documents.sync_reviewer_rows`, also on league creation) | review queue across every rescue league (My reviews); assignments hang off the per-league row |
| Referee | `soccer.Referee.user` + `MatchReferee` | assigned matches, unchanged |

**The tournament-wide EDITOR membership is removed** (D-ACCESS-00-1, option C). Migration `core/0026_remove_editor_membership` turns every EDITOR into a Rescue judge plus a Scorekeeper and deletes the row; it is one-way. The judge role has no pages until the planned "My runs" page, so the scoring a former editor did in rescue (judge screens, run edit) now needs the rescue committee role; rescue maps, schedules and team contacts need it too. `TournamentMembership` now only holds hosts.

Any staff grant, reviewer grant or referee link makes a private tournament visible (D-ACCESS-03-1 option B: derived from links and grants, no extra membership row); internal pages still need their capability.

## Roles

Six roles exist; nothing narrower can be granted.

### Rescue

| Role | Can |
|---|---|
| Rescue committee | everything in rescue: league setup, rounds and fields, maps, schedules, run list and editing (incl. signed runs), judge screens, technical challenge, documents and reviews, cabinet, reservations, surveys (`rescue.team_services`), undisclosed rankings; grants the other rescue roles. Cabinet shows only rescue folders; surveys must target rescue leagues or teams (untargeted or soccer-targeted surveys stay host-only); team-portal previews skip the deadline gates like a host's |
| Rescue judge | **no capabilities.** The grant only makes a private tournament visible (dashboard); every rescue page answers 403 and no rescue link is shown. A dedicated "My runs" page is planned for a later PR |
| Document reviewer | the review queue and form (My reviews) in every rescue league; the per-league Reviewers page can still add a reviewer for one league |

### Soccer

| Role | Can |
|---|---|
| Soccer committee | everything in soccer: league setup, fixtures/Swiss/auto-place/advance, referees, inspection, results incl. reopening matches; grants the other soccer roles |
| Scorekeeper | results desk: enter unsigned results for every match; stage progress |
| Robot inspector | inspection desk only: dashboard, scan, robot checks, modules, photos |

Referee management stays with the soccer committee and hosts. Removed roles: Field builder, Map designer (rescue) and Referee coordinator (soccer); the finer map, field and draft capabilities went with them.

Host-only stays: tournament settings, visibility and delete, league create/reorder, mail, shared fields (venues), map Save-As into another tournament, soccer cabinet folders, and surveys that are untargeted or target soccer teams.

## Granting (Users & roles panel)

`/t/<slug>/staff/`, linked in the sidebar for anyone holding `staff.grant`.

- Hosts and admins grant every role and can add or remove hosts.
- A committee member grants the **non-committee** roles of their own sport and revokes them. Every grant covers its whole sport, leagues created later included; there are no league or sub-league scopes.
- The grant form picks from accounts already working in this tournament or another tournament of its region, or takes any email ("Someone else"). One account can hold several roles (e.g. judge and document reviewer); its capabilities are the union.
- A new email gets a passwordless account (`core.views.auth._get_or_create_user`) and a mail naming the role and linking the sign-in page. Login links stay bound to the browser that requested them, so the mail cannot sign them in directly.
- The reviewer roster (Documents → Reviewers) also lists inherited site/region admins and rescue role holders, and links here to add a reviewer by email. A reviewer grant is mirrored into `RescueDocumentReviewer` rows (one per rescue league, `via_grant=True`) so review assignments keep a row to hang off; revoking the grant deletes only those rows, never a row a host added by hand.
- The panel also lists every grant and who granted it (people by email only), filterable by text, league (Rescue/Soccer: the role's sport) and role, and the role catalogue generated from `core/roles.py`.

## Focus mode (what a role holder sees)

Anyone with a staff role, a reviewer grant or a referee link, but no host rights, gets a **focused** navigation (`nav_focus` in `core/context_processors.py`): only the pages their roles need.

- Sidebar: Dashboard, then Leagues (only with league setup), Teams (setup or team contacts), Rescue (any rescue work), Referees (referee managers), Users & roles, Enter results, My matches, My reviews, each only when the role needs it.
- League tree and the dashboard's "Your leagues": only leagues the role works in (`core.roles.WORK_CAPS`; reviewing alone does not count, and a judge has no capability at all). The league page is linked only with setup or schedule rights; stages only when the role has a page there (rescue maps/runs/scoring, technical challenge scoring, soccer progress).
- Pages: the rescue landing lists only the role's leagues and cards; public links such as Standings, Fields or Ranking are hidden unless the role needs them.

Hosts, admins and public visitors keep the full navigation. Focus mode hides links; public pages of a public tournament can still be opened by URL.

## Code map

- `core/roles.py`: `Sport`, `Cap`, `CAP_LABELS`, `ROLES`.
- `core/scopes.py`: `StaffSnapshot`/`staff_snapshot` (one load per request), `can`, `leagues_with`, `grantable_roles`, `can_revoke_role`.
- `core/mixins.py`: `CapabilityRequiredMixin` (`required_caps = Cap.X` or `{"GET": …, "POST": …}`; checks in `self.league`, else `capability_sport`), `self.staff`, and `caps` in every scoped template context (`{% if "league.configure" in caps %}`); `SoccerStageMixin` (404 on non-soccer stages for soccer-only stage views).
- `core/context_processors.py`: sidebar links from per-league capabilities.

## Tests

- `core/tests/test_role_link_crawl.py`: per role, follows every tournament link two levels deep from the dashboard and fails on any 403, 404 or login bounce.

## Open points

- Tablet accounts (#281) and rescue run assignment for referees (#296) are not covered.
- A full URL × role status matrix generated from the registry (#239); the crawl test covers links only.
- Whether committee members may create leagues of their own sport (D-ACCESS-00-2).
