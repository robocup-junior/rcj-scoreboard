# League-scoped access and discipline-aware navigation

**Status:** proposed, deferred; adopted as the role-model base and extended by [`2026-10-14-access-matrix-roles-design.md`](2026-10-14-access-matrix-roles-design.md) (sport-wide grants, full access matrix, capability registry, private-tournament visibility, users panel)
**Date:** 2026-09-30
**Related specs:** [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md), [`2026-04-23-sidebar-ia-phase1-wiring-design.md`](2026-04-23-sidebar-ia-phase1-wiring-design.md)

## Problem

Operational access is currently tournament-wide even though result entry and most
Rescue administration are league-specific:

- `TournamentMembership.Role.EDITOR` grants `can_enter_results()` for every
  league in the tournament.
- The tournament sidebar always renders the **Rescue** link.
- **Enter result** is gated by the tournament-wide `nav_can_enter_results`
  predicate and always opens the Soccer result-entry grid.
- Rescue judge views also use `EditorRequiredMixin`, so a Rescue operator gains
  the Soccer result-entry permission as a side effect.
- Site admins, region admins, tournament hosts, and tournament editors are not
  separated by discipline in navigation or authorization.

This produces irrelevant navigation and grants broader write access than an
operator's assignment requires. Hiding links alone is insufficient: direct URLs
must enforce the same league boundary.

## Goals

1. Assign administrator and judge/operator access per `League`.
2. Keep site admins, the tournament's region admins, and tournament hosts as
   explicit all-league overrides.
3. Show operational navigation only when the caller has access to at least one
   applicable league.
4. Scope every league-specific write query and object lookup to the caller's
   authorized leagues.
5. Support users who work in several leagues or in both Soccer and Rescue.
6. Preserve existing public read behavior and per-match Soccer referee access.
7. Remove the tournament-wide editor permission after migrating existing data;
   do not retain two competing authorization systems.

## Non-goals

- Redesigning public standings, rankings, or tournament discovery.
- Replacing Soccer referee scheduling, eligibility, or match assignment.
- Replacing Rescue document-reviewer grants; document review remains a narrower
  permission than judging runs.
- Giving league administrators authority to grant roles or promote themselves.
  Tournament hosts continue to manage access.
- Changing scoring rules, result workflows, or league ownership of stages.
- Treating hidden navigation as an authorization control.

## Role model

Add a league-scoped grant model in `core`:

```python
class LeagueMembership(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Administrator"
        JUDGE = "judge", "Judge"

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    league = models.ForeignKey(League, on_delete=models.CASCADE)
    role = models.CharField(max_length=16, choices=Role.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "league"],
                name="core_league_membership_user_league_unique",
            ),
        ]
```

A user has at most one role per league. `ADMIN` includes judge/result-entry
rights for that league; `JUDGE` can enter or correct results but cannot alter
league configuration.

### Override hierarchy

| Principal | Read public league | Judge/enter results | Administer league | Manage memberships |
|---|:-:|:-:|:-:|:-:|
| Site admin | yes | every league | every league | yes |
| Region admin for tournament region | yes | every league | every league | yes |
| Tournament host | yes | every league | every league | yes |
| League administrator | yes | granted league | granted league | no |
| League judge | yes | granted league | no | no |
| Assigned Soccer referee | yes | assigned match only | no | no |
| Rescue document reviewer | according to tournament visibility | document review only | no | no |
| Public viewer | public surfaces only | no | no | no |

A tournament host remains represented by `TournamentMembership(role="host")`.
The league roles do not weaken site/region/host overrides.

### Existing editor migration

The cutover is explicit:

1. Add `LeagueMembership`.
2. For every existing tournament `EDITOR`, create a `JUDGE` grant for every
   league that exists in that tournament at migration time.
3. Update all callers, views, templates, tests, management commands, and admin
   forms to consume league grants.
4. Remove `EDITOR` from `TournamentMembership.Role` and delete the migrated
   editor membership rows.
5. Remove tournament-wide editor branches from `core.scopes`, context
   processors, and mixins.

Existing editors therefore keep equivalent access to existing leagues during
migration. They do not automatically gain access to leagues created later; a
host must grant that access deliberately.

## Authorization API

`core/scopes.py` remains the single source of truth. Add queryset-returning
helpers so list and bulk views can filter in one query:

```python
def leagues_judgeable_by(user_or_token, tournament=None) -> QuerySet[League]: ...
def leagues_administerable_by(user_or_token, tournament=None) -> QuerySet[League]: ...
def can_judge_league(user_or_token, league: League) -> bool: ...
def can_administer_league(user_or_token, league: League) -> bool: ...
```

Requirements:

- Site admin, applicable region admin, and tournament host branches return all
  leagues in scope.
- `ADMIN` grants appear in both querysets; `JUDGE` grants appear only in the
  judgeable queryset.
- Inactive and anonymous users receive empty write querysets.
- Queryset helpers remain composable and unsliced.
- Callers that already loaded a league use the boolean predicates; collection
  and bulk views use the querysets rather than checking rows in a loop.

Replace the broad `EditorRequiredMixin` on league-owned views with:

- `LeagueJudgeRequiredMixin` for score/run entry.
- `LeagueAdminRequiredMixin` for league configuration.

Both resolve the league from the full tournament + league URL scope before the
permission check. A league outside the URL's tournament returns `404`; a visible
but unauthorized league returns `403`.

Tournament-wide operational views must not use a boolean shortcut. They filter
their content to `leagues_judgeable_by()` or
`leagues_administerable_by()` and return `403` when that set is empty.
Truly tournament-wide configuration remains host-only.

## Discipline-specific behavior

### Soccer

- **Enter result** appears only when the caller can judge at least one Soccer
  league in the current tournament.
- The result-entry grid includes matches only from those authorized leagues.
  Posted match IDs are resolved through the same filtered queryset.
- League administrators and judges can enter results only for their granted
  Soccer leagues.
- A `Referee` linked to a user retains existing per-match access through
  `MatchReferee`; `RefereeLeagueEligibility` remains a scheduling constraint,
  not an authorization grant.
- A referee with no league grant sees **My matches**, not the bulk
  **Enter result** surface.

### Rescue

- **Rescue** appears only when the caller can read an applicable Rescue surface
  or has an operational grant for at least one Rescue league. Operational cards
  and actions are limited to granted leagues.
- Rescue run judging uses `can_judge_league()` for the run's league.
- Rescue configuration, maps, rounds, fields, and other administrative actions
  use the narrowest applicable scope. League-owned resources require league
  administrator access. Resources that genuinely span the whole tournament
  remain host-only.
- Rescue document reviewers keep access only to their assigned document-review
  workflow; the reviewer grant does not expose run judging or administration.

### Mixed-discipline users

Permissions are the union of grants. A user granted Soccer league A and Rescue
league B sees the Soccer result-entry surface filtered to A and the Rescue
workspace filtered to B. No single "primary discipline" field is introduced.

## Navigation

`core.context_processors.nav` supplies already-filtered navigation data rather
than exposing broad booleans:

- `nav_judgeable_soccer_leagues`
- `nav_administerable_soccer_leagues`
- `nav_judgeable_rescue_leagues`
- `nav_administerable_rescue_leagues`
- `nav_show_soccer_results`
- `nav_show_rescue`

`templates/_sidebar.html` then follows these rules:

1. Site admin, applicable region admin, and tournament host see every league and
   both discipline workspaces present in the tournament.
2. League administrators and judges see operational links only for granted
   leagues.
3. **Enter result** is absent when `nav_show_soccer_results` is false.
4. **Rescue** is absent when `nav_show_rescue` is false.
5. **My matches** remains independent and is shown to linked Soccer referees.
6. Nested stage links use the filtered league collection for operational users;
   public read navigation remains governed by tournament publication rules.
7. Empty discipline workspaces are not rendered merely because their URL exists.

Navigation predicates and view predicates must derive from the same scope
helpers. Templates must never reconstruct role logic.

## Membership management

Add a host-only league-access section to the existing tournament member
management surface:

- Select one or more leagues.
- Select `Administrator` or `Judge`.
- Add, change, and revoke grants.
- Show each user's grants grouped by discipline and league.
- Prevent duplicate grants through the database constraint and form validation.
- Do not automatically grant access when a new league is created.

Site and region admins need no materialized league rows because their access is
an override. Tournament hosts also need no per-league rows unless they hold a
separate non-host account.

## Query and security requirements

- The sidebar performs a bounded number of membership queries independent of
  the number of leagues; use filtered querysets/prefetching, not per-league
  `.exists()` calls.
- Every POST resolves its target through an authorized queryset. Checking a
  sidebar flag or trusting a submitted league ID is prohibited.
- Bulk result operations reject or omit unauthorized rows consistently; they
  must not partially update a submitted cross-league payload without reporting
  the rejected objects.
- Audit-log actor behavior remains unchanged. The affected league is available
  from the target object and does not need duplication in audit metadata.
- Removing a grant takes effect on the next request; no session-cached grant
  list is authoritative.

## Testing

### Scope tests

Cover each helper and predicate for:

- site admin;
- region admin in the tournament's region and in another region;
- tournament host;
- league administrator;
- league judge;
- a grant for another league in the same tournament;
- a grant for a league in another tournament;
- inactive user;
- authenticated user without a grant;
- anonymous user.

Also assert that `ADMIN` implies judging, `JUDGE` does not imply administration,
and mixed grants return their exact union.

### Navigation tests

Render the same mixed Soccer/Rescue tournament for each role and assert:

- Soccer-only judge: **Enter result** present, **Rescue** absent.
- Rescue-only judge: **Rescue** present, **Enter result** absent.
- Soccer-only administrator: Soccer operational links only.
- Rescue-only administrator: Rescue operational links only.
- Mixed-role user: both links present, each filtered to granted leagues.
- Plain Soccer referee: **My matches** present, bulk **Enter result** absent.
- Host/site/region override: all applicable links present.
- Viewer: no operational links that would return `403`.

### Authorization integration tests

For both disciplines, test direct URLs as well as navigation:

- A grant allows GET and POST for its own league.
- The same user receives `403` for another visible league.
- Cross-tournament object IDs cannot escape URL scoping and return `404`.
- Soccer bulk result entry lists and accepts only authorized matches.
- Rescue run judging accepts only runs in authorized leagues.
- League judges cannot open administrative forms.
- League administrators can judge and administer their own league.
- Grant revocation takes effect on the next request.

### Migration tests

- Every old tournament editor receives one `JUDGE` grant per existing league.
- Existing hosts are unchanged and receive no redundant grants.
- Tournaments with no leagues migrate without failure.
- Re-running the data migration is idempotent.
- After cutover, no `TournamentMembership(role="editor")` rows or editor choice
  remain.

## Acceptance criteria

1. A Soccer-only judge or administrator cannot see or directly access Rescue
   operational surfaces.
2. A Rescue-only judge or administrator cannot see or directly access Soccer
   bulk result entry.
3. A user can hold different roles in different leagues and receives exactly
   the union of those permissions.
4. Site admins, applicable region admins, and tournament hosts retain explicit
   all-league access.
5. Soccer referee match access and Rescue document-reviewer access remain
   narrow and unchanged.
6. Existing tournament editors are migrated without losing access to existing
   leagues.
7. Navigation and backend authorization use the same scope functions.
8. No tournament-wide editor compatibility path remains after migration.
9. Scope, navigation, direct-URL, POST, revocation, and migration tests cover
   both Soccer and Rescue.
