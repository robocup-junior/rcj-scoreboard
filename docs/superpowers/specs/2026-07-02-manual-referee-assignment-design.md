# Manual referee assignment on the match page

**Status:** approved design (2026-07-02)
**Branch base:** `main`

## Problem

`MatchReferee` rows (the referee↔match link) can currently only be created
two ways:

- **Auto-place** (`soccer/scheduling.py::autoplace_stage`) — bulk, load-balanced
  across all eligible referees; it picks its own referees and does not let a
  host place a *specific* referee on a *specific* match.
- **Django admin** (`MatchRefereeInline` / `MatchRefereeAdmin`) — power-user only.

There is no host-facing UI in the app to manually assign a chosen referee to a
chosen match. This spec adds one.

A compounding reality: referees imported/created for an event typically have **no
availability windows** yet, and `MatchReferee.clean()` refuses an assignment
unless the referee has a window covering the match interval. A strict UI would
therefore be unusable until every referee has windows entered. The design
deliberately relaxes that for the host-initiated path.

## Goals

- Let a host place a specific referee on a specific match, with a role, from the
  match page.
- Support several referees per match (one Main plus Assistants / Reserves).
- Remain usable when referees have no availability windows: relax the
  window/eligibility/conflict checks to **non-blocking warnings** for the manual
  path, while keeping hard structural guards.
- Leave the existing admin and auto-place paths **strictly** validated and their
  behavior/tests unchanged.

## Non-goals

- Assigning referees to **terminal** (completed/forfeited/cancelled) matches —
  out of scope for v1; assignment matters pre-match. The section renders only on
  the editable match page.
- Bulk / per-stage assignment board (a separate future feature).
- Editing an existing assignment's role in place (remove + re-add instead).
- Reproducing CatiGoal's per-match assignments automatically (separate work).

## UX

On the non-terminal match-edit page (`/t/<slug>/matches/<code>/edit/`), add a
**host-only** "Referees" section below the result form. It renders only when the
viewer is a tournament editor; an assigned referee editing their own match does
not see it.

```
── Referees ─────────────────────────────────
 Assigned
   • Nathan Adams — Main       [remove]
   • Ivan Kolarić — Assistant  ⚠ no availability window covering this slot   [remove]
 Add
   [ referee ▾ ]  [ role: Main ▾ ]  (Assign)
```

- Assign and remove are POSTs that redirect back to the same page with a Django
  messages flash (success, plus any warnings).
- Soft warnings render inline next to each affected assignee and are also
  flashed on assign.
- The referee dropdown lists active referees in the tournament not already
  assigned to this match.

## Permissions

- The assign/remove endpoints and the section are gated on
  `core.scopes.can_enter_results` (site/region admin, host, editor) via
  `EditorRequiredMixin` — **not** `MatchEditAccessMixin`, so a referee with
  per-match edit access cannot assign.
- `MatchEditView.get` computes `can_assign = can_enter_results(user, tournament)`
  and only then adds the referee context (assignees, assignable list, warnings).

## Routes & views (`soccer/urls.py`, `soccer/views.py`)

- `POST matches/<str:code>/referees/assign/` → `MatchRefereeAssignView`
  (name `soccer:match_referee_assign`). Reads `referee` (pk) and `role` from
  POST.
- `POST matches/<str:code>/referees/<int:mr_pk>/remove/` →
  `MatchRefereeRemoveView` (name `soccer:match_referee_remove`).

Both subclass `EditorRequiredMixin` and load the match scoped to
`self.tournament` (404 otherwise). On success they redirect to
`soccer:match_edit`.

## Domain logic — new module `soccer/assignments.py`

`MatchReferee.clean()` is left **untouched**. The manual path creates rows with
`MatchReferee.objects.create(...)`, which never invokes `clean()`, and enforces
only the hard subset in the service. Shared predicate helpers are extracted so
`clean()` and the warning computation do not duplicate logic.

Functions:

- `assign_referee(match, referee, role) -> MatchReferee`
  - **Hard guards** (raise `AssignmentError` with a user-facing message):
    - referee is `active`
    - referee belongs to the same tournament as the match
    - match is not a bye
  - **Duplicate**: rely on the existing `(match, referee)` unique constraint;
    catch `IntegrityError` and raise `AssignmentError("already assigned")`.
  - Creates and returns the row (bypassing the soft `clean()` checks).
- `assignment_warnings(match, referee) -> list[str]` — non-blocking soft checks:
  - no availability window covering `[scheduled_start, start+duration)`
  - match's league not in the referee's `RefereeLeagueEligibility`
  - team conflict (referee linked to either competing team via
    `RefereeTeamConflict`)
  - match has no `scheduled_start`
- `assignable_referees(match) -> QuerySet[Referee]` — active referees in the
  tournament not already assigned to this match, ordered for display
  (`position` nulls-last, last name, first name).
- `remove_referee(match, mr_pk) -> None` — delete the `MatchReferee` row scoped
  to the match (the `PROTECT` is on the referee FK, so deleting the assignment
  row itself is allowed). Missing pk → no-op / 404 in the view.

`role` is validated against `MatchReferee.Role` (default `MAIN`).

### Predicate extraction

Extract the window / league-eligibility / team-conflict checks currently inline
in `MatchReferee.clean()` (and mirrored in `scheduling.check_referee_eligibility`)
into small reusable helpers (e.g. `has_covering_window`, `league_eligible`,
`team_conflict`) so `clean()`, the auto-placer's eligibility check, and
`assignment_warnings` share one implementation. This is a refactor with no
behavior change; existing tests must still pass.

## Templates

- New partial `soccer/_match_referees.html`: the assignees list (name, role,
  inline warnings, remove form) and the add form (referee `<select>`, role
  `<select>`, Assign button). Each remove and the add are their own small POST
  forms with CSRF.
- `soccer/match_edit.html` includes the partial when `can_assign` is truthy.

## Testing

- **Service** (`soccer/tests/test_assignments.py`):
  - hard guards reject inactive referee, cross-tournament referee, bye match,
    and duplicate assignment
  - `assign_referee` **succeeds for a referee with no availability window** (the
    core requirement)
  - `assignment_warnings` returns the expected flags for: no window, league not
    eligible, team conflict, unscheduled match; empty list when fully eligible
  - `remove_referee` deletes the row
  - extracted predicate helpers behave identically to the prior inline logic
    (guarded by existing `clean()` / auto-place tests staying green)
- **Permissions / views** (`soccer/tests/test_match_referee_views.py`):
  - host sees the section and can assign + remove
  - an assigned referee (non-editor) does not see the section and gets 403 on
    the assign/remove POSTs
  - anonymous is rejected
- **Integration**: assigning a window-less referee shows the warning and the
  assignment persists across a reload.

## Key trade-off

The relaxation lives in a **service module that bypasses `clean()`**, rather than
loosening `clean()` itself. This keeps admin and auto-place strictly validated
(and their tests unaffected) and confines the "host override" semantics to one
place.
