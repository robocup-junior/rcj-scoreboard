# Hardcoded staff roles

**Status:** implemented on `feat/role-access-demo`, for discussion
**Date:** 2026-10-20
**Issues:** #235 (matrix and roles), #238 (capability registry), #241 (links follow access), #242 (soccer vs rescue), #245 (users panel), #280 (hardcoded, sport-scoped roles)
**Builds on:** `2026-09-30-league-scoped-access-navigation-design.md`, the access-roles design notes on `docs/spec-access-roles`, PR #338 (403 page, editor-only rescue tools) and PR #336 (My reviews), both merged into this branch.

## Idea

Roles are fixed in code (`core/roles.py`); a host cannot invent one. Every view guards on a **capability** (`core.roles.Cap`), never on a role name, so the access matrix lives in one file. Each staff role belongs to one sport and is granted either for **every league of that sport** (also leagues created later) or for **one league** (`core.models.StaffGrant`).

Who holds what:

| Holder | Data | Capabilities |
|---|---|---|
| Site admin, region admin, host | unchanged | everything, every sport |
| Legacy editor | `TournamentMembership(role=EDITOR)` | what it had before (`editor_caps`), plus read access to rescue rounds/fields |
| Staff role | `StaffGrant(user, tournament, role, league?)` | the role's capabilities in its sport/league |
| Document reviewer | `rescue.RescueDocumentReviewer` (per league) | review queue (assignments hang off that row) |
| Referee | `soccer.Referee.user` + `MatchReferee` | assigned matches, unchanged |

Any staff grant or reviewer grant makes a private tournament visible; internal pages still need their capability.

## Roles

### Rescue

| Role | Can |
|---|---|
| Rescue committee | everything in rescue: league setup, schedules, maps, documents and reviews, results incl. signed runs, undisclosed rankings; grants the other rescue roles |
| Rescue judge | score runs (run edit, Line/Maze/Simulation judge, technical challenge); see the schedule and run list, rounds and fields, **finished** maps |
| Field builder | **read-only finished maps** (list, map view, JSON, PDF without drafts); drafts 404; rounds, fields and schedule read |
| Map designer | create, edit, import, delete maps incl. drafts; rounds and fields read |
| Document reviewer | the review queue and form of one league (My reviews) |

### Soccer

| Role | Can |
|---|---|
| Soccer committee | everything in soccer: league setup, fixtures/Swiss/auto-place/advance, referees, inspection, results incl. reopening matches; grants the other soccer roles |
| Scorekeeper | results desk: enter unsigned results for every match of the scope; stage progress |
| Referee coordinator | referee roster and availability; assign/remove referees on matches |
| Robot inspector | inspection desk: dashboard, scan, robot checks, modules, photos |

Host-only stays: tournament settings, visibility and delete, league create/reorder, mail, cabinet, reservations, surveys, shared fields (venues), map Save-As into another tournament.

## Granting (Users & roles panel)

`/t/<slug>/staff/`, linked in the sidebar for anyone holding `staff.grant`.

- Hosts and admins grant every role in any scope, and can add or remove hosts.
- A committee member grants the **non-committee** roles of their own sport; sport-wide only if their own committee grant is sport-wide, else only in their league. They can revoke only what they could grant.
- A new email gets a passwordless account (`core.views.auth._get_or_create_user`); they sign in with the normal login link. No invitation mail is sent yet.
- The panel also lists every grant with its source and the role catalogue generated from `core/roles.py`.

## Focus mode (what a role holder sees)

Anyone with a staff role, a reviewer grant or a referee link, but no host or editor rights, gets a **focused** navigation (`nav_focus` in `core/context_processors.py`): only the pages their roles need.

- Sidebar: Dashboard, then Leagues (only with league setup), Teams (setup or team contacts), Rescue (any rescue work), Referees (referee managers), Users & roles, Enter results, My matches, My reviews, each only when the role needs it.
- League tree and the dashboard's "Your leagues": only leagues the role works in (`core.roles.WORK_CAPS`; reviewing alone does not count). The league page is linked only with setup or schedule rights; stages only when the role has a page there (rescue maps/runs/scoring, technical challenge scoring, soccer progress).
- Pages: the rescue landing lists only the role's leagues and cards; public links such as Standings, Fields or Ranking are hidden unless the role needs them.

Hosts, editors, admins and public visitors keep the full navigation. Focus mode hides links; public pages of a public tournament can still be opened by URL.

## Code map

- `core/roles.py`: `Sport`, `Cap`, `CAP_LABELS`, `ROLES`, `editor_caps`.
- `core/scopes.py`: `StaffSnapshot`/`staff_snapshot` (one load per request), `can`, `leagues_with`, `caps_in`, `grantable_scopes`, `can_grant`.
- `core/mixins.py`: `CapabilityRequiredMixin` (`required_caps = Cap.X` or `{"GET": …, "POST": …}`; checks in `self.league`, else `capability_sport`), `self.staff`, and `caps` in every scoped template context (`{% if "rescue.maps.edit" in caps %}`).
- `core/context_processors.py`: sidebar links from per-league capabilities.

## Open points

- Invitation mail on grant (#245).
- Tablet accounts (#281) and rescue run assignment for referees (#296) are not covered yet.
- A URL × role test generated from the registry (#239).
- Whether committee members may create leagues of their own sport (D-ACCESS-00-2).
