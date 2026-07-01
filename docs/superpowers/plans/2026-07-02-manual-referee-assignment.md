# Manual Referee Assignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a host-only UI on the match-edit page to manually assign a specific referee (with a role) to a specific match.

**Architecture:** A new `soccer/assignments.py` service enforces the *hard* assignment guards and persists via `MatchReferee.objects.bulk_create` (the sanctioned escape hatch that bypasses `MatchReferee.clean()` and the `m2m_changed` guard), while computing *soft* eligibility issues as non-blocking warnings. Two host-only POST views (`MatchRefereeAssignView`, `MatchRefereeRemoveView`) drive it, and `MatchEditView` renders a "Referees" section from a new template partial when the viewer is an editor. `MatchReferee.clean()` and the admin/auto-place paths are left strictly validated and unchanged.

**Tech Stack:** Django 6.0, class-based views, pytest + factory_boy, Bootstrap templates.

## Global Constraints

- Branch from `main`: `mrshu/manual-referee-assignment` (already created).
- Run Django management/pytest with `DEBUG=True` (a settings tripwire aborts on the dev secret when `DEBUG=False`).
- No AI attribution anywhere. Conventional Commits; commit body explains why + what.
- Relaxation semantics (host override) live ONLY in `soccer/assignments.py`; do not modify `MatchReferee.clean()`, `soccer/admin.py`, or `soccer/scheduling.py` behavior.
- Permission gate for all new endpoints/section: `core.scopes.can_enter_results` via `core.mixins.EditorRequiredMixin` — NOT `MatchEditAccessMixin` (referees must not be able to assign).
- Manual path persists with `MatchReferee.objects.bulk_create([...])` wrapped in `transaction.atomic()`; never `.create()`/`.save()` (those run `clean()`).
- Scope: only the non-terminal `soccer/match_edit.html` page. Terminal matches are out of scope.

---

## File Structure

- **Create** `soccer/assignments.py` — service: `AssignmentError`, `assign_referee`, `assignment_warnings`, `assignable_referees`, `remove_referee`, plus private predicate helpers.
- **Create** `soccer/tests/test_assignments.py` — service unit tests.
- **Create** `templates/soccer/_match_referees.html` — the host-only "Referees" section partial.
- **Create** `soccer/tests/test_match_referee_views.py` — view/permission/integration tests.
- **Modify** `soccer/urls.py` — two new routes.
- **Modify** `soccer/views.py` — `MatchRefereeAssignView`, `MatchRefereeRemoveView`; extend `MatchEditView.get` context.
- **Modify** `templates/soccer/match_edit.html` — include the partial when `can_assign`.

Reference facts (verified in the codebase):
- `MatchReferee` fields: `match` FK, `referee` FK (PROTECT), `role` (`Role.MAIN/ASSISTANT/RESERVE`, default MAIN), `assigned_at`; unique `(match, referee)`; `related_name="match_referees"` on match, `"match_assignments"` on referee.
- `MatchReferee.save()` calls `self.clean()`; `bulk_create` bypasses both.
- `effective_match_duration(match)` lives in `soccer.scheduling`.
- Eligibility models: `RefereeAvailability` (`starts_at`/`ends_at`), `RefereeLeagueEligibility` (`referee`,`league`), `RefereeTeamConflict` (`referee`,`team`).
- `Referee` has `active` (bool) and `position` (nullable int); `tournament_id` FK.
- `Match` has `.is_bye`, `.code`, `.scheduled_start`, `.home_team_id`, `.away_team_id`, `.stage.league_id`, `.stage.league.tournament_id`.
- Factories: `MatchFactory` (scheduled), `RefereeFactory`, `RefereeAvailabilityFactory`, `RefereeLeagueEligibilityFactory`, `RefereeTeamConflictFactory`, `MatchRefereeFactory`, `TournamentMembershipFactory(role="editor"|"host")`, `LeagueFactory`, `StageFactory`, `TeamFactory`, `UserFactory`.

---

### Task 1: Warnings + predicate helpers (`soccer/assignments.py`)

**Files:**
- Create: `soccer/assignments.py`
- Test: `soccer/tests/test_assignments.py`

**Interfaces:**
- Produces: `assignment_warnings(match, referee) -> list[str]`; private `_has_covering_window(referee, match) -> bool`, `_league_eligible(referee, match) -> bool`, `_conflicted_sides(referee, match) -> list[str]`.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_assignments.py
import datetime

import pytest
from django.utils import timezone

from soccer import assignments
from soccer.tests.factories import (
    LeagueFactory,
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    StageFactory,
    TeamFactory,
)


def _wire_match(tournament=None):
    """A scheduled match plus a referee in the same tournament."""
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    referee = RefereeFactory(tournament=tournament)
    return match, referee


@pytest.mark.django_db
def test_warnings_flags_missing_window_and_league():
    match, referee = _wire_match()
    # No availability window, no league eligibility, no conflicts.
    warnings = assignments.assignment_warnings(match, referee)
    assert any("availability window" in w for w in warnings)
    assert any("eligible" in w for w in warnings)


@pytest.mark.django_db
def test_warnings_empty_when_fully_eligible():
    match, referee = _wire_match()
    RefereeLeagueEligibilityFactory(referee=referee, league=match.stage.league)
    RefereeAvailabilityFactory(
        referee=referee,
        starts_at=match.scheduled_start - datetime.timedelta(hours=1),
        ends_at=match.scheduled_start + datetime.timedelta(hours=2),
    )
    assert assignments.assignment_warnings(match, referee) == []


@pytest.mark.django_db
def test_warnings_reports_team_conflict():
    match, referee = _wire_match()
    RefereeLeagueEligibilityFactory(referee=referee, league=match.stage.league)
    RefereeAvailabilityFactory(
        referee=referee,
        starts_at=match.scheduled_start - datetime.timedelta(hours=1),
        ends_at=match.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeTeamConflictFactory(referee=referee, team=match.home_team)
    warnings = assignments.assignment_warnings(match, referee)
    assert any("conflict with the home team" in w for w in warnings)


@pytest.mark.django_db
def test_warnings_reports_unscheduled_match():
    match, referee = _wire_match()
    match.scheduled_start = None
    match.save(update_fields=["scheduled_start"])
    warnings = assignments.assignment_warnings(match, referee)
    assert any("not scheduled" in w for w in warnings)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.assignments'`.

- [ ] **Step 3: Write minimal implementation**

```python
# soccer/assignments.py
"""Host-initiated manual referee assignment (relaxed).

The bulk auto-placer and the admin inline create ``MatchReferee`` rows
through ``MatchReferee.clean()`` (strict: availability window + league
eligibility + no team conflict required). This service is the *host
override* path: it enforces only the hard structural guards and reports
the rest as non-blocking warnings, so a host can place a specific
referee even before availability windows are entered.

It persists via ``MatchReferee.objects.bulk_create`` — the model's
documented raw-write escape hatch that bypasses ``clean()`` and the
``m2m_changed`` guard. The read-only predicate helpers below mirror the
ORM filters in ``MatchReferee.clean`` / ``scheduling.check_referee_eligibility``;
we mirror rather than refactor that validated code on purpose.
"""

from __future__ import annotations

from soccer.models import RefereeAvailability, RefereeLeagueEligibility, RefereeTeamConflict
from soccer.scheduling import effective_match_duration


def _has_covering_window(referee, match) -> bool:
    end = match.scheduled_start + effective_match_duration(match)
    return RefereeAvailability.objects.filter(
        referee=referee,
        starts_at__lte=match.scheduled_start,
        ends_at__gte=end,
    ).exists()


def _league_eligible(referee, match) -> bool:
    return RefereeLeagueEligibility.objects.filter(
        referee=referee, league_id=match.stage.league_id
    ).exists()


def _conflicted_sides(referee, match) -> list[str]:
    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    if not team_ids:
        return []
    conflicted = set(
        RefereeTeamConflict.objects.filter(
            referee=referee, team_id__in=team_ids
        ).values_list("team_id", flat=True)
    )
    sides = []
    if match.home_team_id in conflicted:
        sides.append("home")
    if match.away_team_id in conflicted:
        sides.append("away")
    return sides


def assignment_warnings(match, referee) -> list[str]:
    """Non-blocking soft issues for a manual assignment (may be empty)."""
    warnings: list[str] = []
    if match.scheduled_start is None:
        warnings.append("Match is not scheduled yet — availability can't be checked.")
    elif not _has_covering_window(referee, match):
        warnings.append("No availability window covering this match slot.")
    if not _league_eligible(referee, match):
        warnings.append(f"Referee is not marked eligible for {match.stage.league.name}.")
    sides = _conflicted_sides(referee, match)
    if sides:
        suffix = "s" if len(sides) > 1 else ""
        warnings.append(f"Referee has a conflict with the {' and '.join(sides)} team{suffix}.")
    return warnings
```

- [ ] **Step 4: Run test to verify it passes**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -v`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add soccer/assignments.py soccer/tests/test_assignments.py
git commit -F - <<'EOF'
feat(soccer): add assignment_warnings for manual referee assignment

First slice of the host-override assignment service: read-only helpers
that mirror the eligibility filters in MatchReferee.clean and report
missing availability windows, league ineligibility, team conflicts, and
unscheduled matches as non-blocking warnings.
EOF
```

---

### Task 2: `assign_referee` + hard guards (`soccer/assignments.py`)

**Files:**
- Modify: `soccer/assignments.py`
- Test: `soccer/tests/test_assignments.py`

**Interfaces:**
- Consumes: nothing from Task 1 beyond the module.
- Produces: `class AssignmentError(Exception)`; `assign_referee(match, referee, role="main") -> MatchReferee`.

- [ ] **Step 1: Write the failing test**

```python
# append to soccer/tests/test_assignments.py
from django.db import IntegrityError  # noqa: E402  (top-of-file import in real edit)

from soccer.models import MatchReferee  # noqa: E402
from soccer.tests.factories import TournamentFactory  # noqa: E402


@pytest.mark.django_db
def test_assign_referee_succeeds_without_any_window():
    """The core requirement: a window-less referee can still be assigned."""
    match, referee = _wire_match()
    mr = assignments.assign_referee(match, referee, role="main")
    assert mr.pk is not None
    assert mr.role == "main"
    assert MatchReferee.objects.filter(match=match, referee=referee).count() == 1


@pytest.mark.django_db
def test_assign_referee_rejects_inactive():
    match, referee = _wire_match()
    referee.active = False
    referee.save(update_fields=["active"])
    with pytest.raises(assignments.AssignmentError, match="active"):
        assignments.assign_referee(match, referee)


@pytest.mark.django_db
def test_assign_referee_rejects_cross_tournament():
    match, _ = _wire_match()
    other = RefereeFactory(tournament=TournamentFactory())
    with pytest.raises(assignments.AssignmentError, match="different tournament"):
        assignments.assign_referee(match, other)


@pytest.mark.django_db
def test_assign_referee_rejects_duplicate():
    match, referee = _wire_match()
    assignments.assign_referee(match, referee)
    with pytest.raises(assignments.AssignmentError, match="already assigned"):
        assignments.assign_referee(match, referee)


@pytest.mark.django_db
def test_assign_referee_rejects_unknown_role():
    match, referee = _wire_match()
    with pytest.raises(assignments.AssignmentError, match="role"):
        assignments.assign_referee(match, referee, role="umpire")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -k assign_referee -v`
Expected: FAIL — `AttributeError: module 'soccer.assignments' has no attribute 'assign_referee'`.

- [ ] **Step 3: Write minimal implementation**

Add imports at the top of `soccer/assignments.py`:

```python
from django.db import IntegrityError, transaction

from soccer.models import MatchReferee
```

Append:

```python
class AssignmentError(Exception):
    """A manual assignment violated a hard structural guard."""


def assign_referee(match, referee, role: str = MatchReferee.Role.MAIN) -> MatchReferee:
    """Assign ``referee`` to ``match`` with ``role``, relaxed.

    Enforces only the hard guards (active, same tournament, not a bye,
    known role, not already assigned) and persists via bulk_create,
    bypassing the soft ``clean()`` checks. Raises ``AssignmentError``
    with a user-facing message on any hard-guard failure.
    """
    if role not in MatchReferee.Role.values:
        raise AssignmentError(f"Unknown referee role {role!r}.")
    if not referee.active:
        raise AssignmentError("Referee is not active and cannot be assigned.")
    if referee.tournament_id != match.stage.league.tournament_id:
        raise AssignmentError("Referee belongs to a different tournament.")
    if match.is_bye:
        raise AssignmentError("Cannot assign a referee to a bye match.")
    try:
        with transaction.atomic():
            rows = MatchReferee.objects.bulk_create(
                [MatchReferee(match=match, referee=referee, role=role)]
            )
    except IntegrityError as exc:
        raise AssignmentError(
            f"{referee} is already assigned to {match.code}."
        ) from exc
    return rows[0]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -v`
Expected: PASS (9 passed total).

- [ ] **Step 5: Commit**

```bash
git add soccer/assignments.py soccer/tests/test_assignments.py
git commit -F - <<'EOF'
feat(soccer): add assign_referee host-override service

assign_referee enforces the hard guards (active, same tournament, not a
bye, known role, no duplicate) and persists via MatchReferee.bulk_create,
the documented escape hatch that bypasses clean(). This lets a host place
a window-less referee, surfacing eligibility gaps as warnings instead.
EOF
```

---

### Task 3: `assignable_referees` + `remove_referee` (`soccer/assignments.py`)

**Files:**
- Modify: `soccer/assignments.py`
- Test: `soccer/tests/test_assignments.py`

**Interfaces:**
- Produces: `assignable_referees(match) -> QuerySet[Referee]`; `remove_referee(match, mr_pk) -> bool`.

- [ ] **Step 1: Write the failing test**

```python
# append to soccer/tests/test_assignments.py
@pytest.mark.django_db
def test_assignable_excludes_inactive_and_already_assigned():
    match, referee = _wire_match()
    tournament = match.stage.league.tournament
    other = RefereeFactory(tournament=tournament)
    inactive = RefereeFactory(tournament=tournament, active=False)
    assignments.assign_referee(match, referee)  # now assigned
    ids = set(assignments.assignable_referees(match).values_list("pk", flat=True))
    assert other.pk in ids
    assert referee.pk not in ids  # already assigned
    assert inactive.pk not in ids  # inactive


@pytest.mark.django_db
def test_remove_referee_deletes_row():
    match, referee = _wire_match()
    mr = assignments.assign_referee(match, referee)
    assert assignments.remove_referee(match, mr.pk) is True
    assert MatchReferee.objects.filter(pk=mr.pk).count() == 0
    assert assignments.remove_referee(match, mr.pk) is False  # already gone
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -k "assignable or remove_referee" -v`
Expected: FAIL — `AttributeError: module 'soccer.assignments' has no attribute 'assignable_referees'`.

- [ ] **Step 3: Write minimal implementation**

Add import at the top of `soccer/assignments.py`:

```python
from django.db.models import F

from soccer.models import Referee
```

Append:

```python
def assignable_referees(match):
    """Active referees in the match's tournament not already assigned."""
    tournament_id = match.stage.league.tournament_id
    assigned_ids = MatchReferee.objects.filter(match=match).values_list(
        "referee_id", flat=True
    )
    return (
        Referee.objects.filter(tournament_id=tournament_id, active=True)
        .exclude(pk__in=assigned_ids)
        .order_by(F("position").asc(nulls_last=True), "last_name", "first_name")
    )


def remove_referee(match, mr_pk) -> bool:
    """Delete the assignment row scoped to ``match``. True if one was removed."""
    deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
    return bool(deleted)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py -v`
Expected: PASS (11 passed total).

- [ ] **Step 5: Commit**

```bash
git add soccer/assignments.py soccer/tests/test_assignments.py
git commit -F - <<'EOF'
feat(soccer): add assignable_referees and remove_referee helpers

assignable_referees lists active, not-yet-assigned referees in the
match's tournament (ordered by position nulls-last, then name) for the
dropdown; remove_referee deletes an assignment row scoped to the match.
EOF
```

---

### Task 4: Host-only assign/remove views + routes

**Files:**
- Modify: `soccer/urls.py`
- Modify: `soccer/views.py`
- Test: `soccer/tests/test_match_referee_views.py`

**Interfaces:**
- Consumes: `assignments.assign_referee`, `assignment_warnings`, `remove_referee`.
- Produces: URL names `soccer:match_referee_assign` (POST, kwargs `slug`,`code`), `soccer:match_referee_remove` (POST, kwargs `slug`,`code`,`mr_pk`).

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_match_referee_views.py
import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from soccer.models import MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    StageFactory,
)
from core.tests.factories import TournamentMembershipFactory, UserFactory


def _wire(client):
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    referee = RefereeFactory(tournament=tournament)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    return tournament, match, referee


@pytest.mark.django_db
def test_host_can_assign_and_remove(client):
    tournament, match, referee = _wire(client)
    assign_url = reverse(
        "soccer:match_referee_assign", kwargs={"slug": tournament.slug, "code": match.code}
    )
    resp = client.post(assign_url, {"referee": referee.pk, "role": "main"})
    assert resp.status_code == 302
    mr = MatchReferee.objects.get(match=match, referee=referee)
    assert mr.role == "main"

    remove_url = reverse(
        "soccer:match_referee_remove",
        kwargs={"slug": tournament.slug, "code": match.code, "mr_pk": mr.pk},
    )
    resp = client.post(remove_url)
    assert resp.status_code == 302
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()


@pytest.mark.django_db
def test_assigned_referee_cannot_assign(client):
    """A referee with per-match edit access is NOT allowed to assign."""
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    ref_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=ref_user)
    MatchRefereeFactory(match=match, referee=referee)  # assigned to THIS match
    other = RefereeFactory(tournament=tournament)
    client.force_login(ref_user)
    url = reverse(
        "soccer:match_referee_assign", kwargs={"slug": tournament.slug, "code": match.code}
    )
    resp = client.post(url, {"referee": other.pk, "role": "main"})
    assert resp.status_code == 403
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_match_referee_views.py -v`
Expected: FAIL — `django.urls.exceptions.NoReverseMatch: Reverse for 'match_referee_assign' not found`.

- [ ] **Step 3: Write minimal implementation**

Add to `soccer/urls.py` inside `urlpatterns` (after the `match_referee_app` path):

```python
    path(
        "matches/<str:code>/referees/assign/",
        views.MatchRefereeAssignView.as_view(),
        name="match_referee_assign",
    ),
    path(
        "matches/<str:code>/referees/<int:mr_pk>/remove/",
        views.MatchRefereeRemoveView.as_view(),
        name="match_referee_remove",
    ),
```

In `soccer/views.py`, extend imports:

```python
from core.mixins import EditorRequiredMixin, HostRequiredMixin
from core.scopes import can_edit_tournament, can_enter_results
from soccer.assignments import (
    AssignmentError,
    assign_referee,
    assignable_referees,
    assignment_warnings,
    remove_referee,
)
from soccer.models import (
    LeagueInspectionProfile,
    Match,
    MatchCapabilityToken,
    MatchReferee,
    Referee,
)
```

Add the two views (place them after `MatchEditView`):

```python
class MatchRefereeAssignView(EditorRequiredMixin, View):
    """Host-only: assign a referee to this match (relaxed, warnings-only)."""

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        match = get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=tournament,
            code=self.kwargs["code"],
        )
        raw_id = (request.POST.get("referee") or "").strip()
        role = request.POST.get("role", MatchReferee.Role.MAIN)
        referee = None
        if raw_id.isdigit():
            referee = Referee.objects.filter(pk=int(raw_id), tournament=tournament).first()
        if referee is None:
            messages.error(request, "Choose a referee to assign.")
            return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)
        try:
            assign_referee(match, referee, role)
        except AssignmentError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Assigned {referee} to {match.code}.")
            for warning in assignment_warnings(match, referee):
                messages.warning(request, warning)
        return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)


class MatchRefereeRemoveView(EditorRequiredMixin, View):
    """Host-only: unassign a referee from this match."""

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        match = get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=tournament,
            code=self.kwargs["code"],
        )
        if remove_referee(match, self.kwargs["mr_pk"]):
            messages.success(request, "Referee unassigned.")
        return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_match_referee_views.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Commit**

```bash
git add soccer/urls.py soccer/views.py soccer/tests/test_match_referee_views.py
git commit -F - <<'EOF'
feat(soccer): host-only assign/remove referee endpoints

Add MatchRefereeAssignView and MatchRefereeRemoveView (EditorRequiredMixin,
POST-only) wired to the assignments service. Gated on can_enter_results so
a referee with per-match edit access cannot assign; invalid referee input
flashes an error, hard-guard failures surface AssignmentError messages, and
soft issues become warning flashes.
EOF
```

---

### Task 5: Referees section on the match-edit page

**Files:**
- Modify: `soccer/views.py` (`MatchEditView.get`)
- Create: `templates/soccer/_match_referees.html`
- Modify: `templates/soccer/match_edit.html`
- Test: `soccer/tests/test_match_referee_views.py`

**Interfaces:**
- Consumes: `assignable_referees`, `assignment_warnings`, `can_enter_results`, `MatchReferee.Role`.
- Produces: template context keys `can_assign` (bool) and `referee_section` (`{"assignees": [{"mr","warnings"}], "assignable": QuerySet, "roles": Role.choices}`).

- [ ] **Step 1: Write the failing test**

```python
# append to soccer/tests/test_match_referee_views.py
@pytest.mark.django_db
def test_match_edit_shows_referee_section_for_host(client):
    tournament, match, referee = _wire(client)
    # assign one referee so the assignee list + a warning render
    client.post(
        reverse(
            "soccer:match_referee_assign",
            kwargs={"slug": tournament.slug, "code": match.code},
        ),
        {"referee": referee.pk, "role": "main"},
    )
    resp = client.get(
        reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})
    )
    body = resp.content.decode()
    assert "Referees" in body
    assert str(referee) in body
    assert "No availability window" in body  # soft warning shown inline


@pytest.mark.django_db
def test_referee_section_hidden_from_assigned_referee(client):
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    ref_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=ref_user)
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(ref_user)
    resp = client.get(
        reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})
    )
    assert resp.status_code == 200
    # The add form action URL must not be present for a non-editor referee.
    assert "referees/assign/" not in resp.content.decode()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_match_referee_views.py -k "section" -v`
Expected: FAIL — `assert "Referees" in body` fails (section not rendered yet).

- [ ] **Step 3: Write minimal implementation**

In `soccer/views.py`, add `match_referees` to `MatchEditView.match_select_related` so the section query is cheap:

```python
    match_select_related = (
        "stage__league__tournament",
        "home_team",
        "away_team",
        "venue",
    )
```

(unchanged tuple above — the assignees use a separate prefetch below.)

Replace the non-terminal `render(...)` block in `MatchEditView.get` with one that adds the referee context for editors:

```python
        form = MatchResultForm(instance=match)
        context = {
            "tournament": self.tournament,
            "match": match,
            "form": form,
            "can_reopen": (
                match.status in (Match.Status.COMPLETED, Match.Status.FORFEITED)
                and can_edit_tournament(request.user, self.tournament)
            ),
            "can_assign": False,
        }
        if can_enter_results(request.user, self.tournament):
            assignees = list(match.match_referees.select_related("referee").all())
            context["can_assign"] = True
            context["referee_section"] = {
                "assignees": [
                    {"mr": mr, "warnings": assignment_warnings(match, mr.referee)}
                    for mr in assignees
                ],
                "assignable": assignable_referees(match),
                "roles": MatchReferee.Role.choices,
            }
        return render(request, "soccer/match_edit.html", context)
```

Create `templates/soccer/_match_referees.html`:

```html
{% comment %}Host-only referee assignment section for match_edit.html.{% endcomment %}
<section class="card mb-3">
  <div class="card-header">Referees</div>
  <div class="card-body">
    {% if referee_section.assignees %}
      <ul class="list-unstyled mb-3">
        {% for item in referee_section.assignees %}
          <li class="d-flex flex-wrap align-items-center gap-2 mb-1">
            <span>{{ item.mr.referee }} — {{ item.mr.get_role_display }}</span>
            {% for warning in item.warnings %}
              <span class="text-warning small">⚠ {{ warning }}</span>
            {% endfor %}
            <form method="post" class="d-inline"
                  action="{% url 'soccer:match_referee_remove' slug=tournament.slug code=match.code mr_pk=item.mr.pk %}">
              {% csrf_token %}
              <button type="submit" class="btn btn-sm btn-outline-danger">Remove</button>
            </form>
          </li>
        {% endfor %}
      </ul>
    {% else %}
      <p class="text-muted mb-3">No referees assigned yet.</p>
    {% endif %}

    <form method="post" class="d-flex flex-wrap gap-2 align-items-end"
          action="{% url 'soccer:match_referee_assign' slug=tournament.slug code=match.code %}">
      {% csrf_token %}
      <div>
        <label class="form-label small mb-0">Referee</label>
        <select name="referee" class="form-select form-select-sm" required>
          <option value="">Choose…</option>
          {% for ref in referee_section.assignable %}
            <option value="{{ ref.pk }}">{{ ref }}</option>
          {% endfor %}
        </select>
      </div>
      <div>
        <label class="form-label small mb-0">Role</label>
        <select name="role" class="form-select form-select-sm">
          {% for value, label in referee_section.roles %}
            <option value="{{ value }}">{{ label }}</option>
          {% endfor %}
        </select>
      </div>
      <button type="submit" class="btn btn-sm btn-primary">Assign</button>
    </form>
  </div>
</section>
```

In `templates/soccer/match_edit.html`, add the include just before the closing `</div>` of the `container` (after the result `<form>`):

```html
  {% if can_assign %}
    {% include "soccer/_match_referees.html" %}
  {% endif %}
</div>
```

- [ ] **Step 4: Run test to verify it passes**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_match_referee_views.py -v`
Expected: PASS (4 passed).

- [ ] **Step 5: Run the full soccer suite for regressions**

Run: `DEBUG=True uv run python -m pytest soccer/tests/test_assignments.py soccer/tests/test_match_referee_views.py soccer/tests/test_match_edit_view.py soccer/tests/test_matchreferee_models.py -q`
Expected: PASS (all green — confirms `clean()`/admin/auto-place behavior is untouched).

- [ ] **Step 6: Commit**

```bash
git add soccer/views.py templates/soccer/_match_referees.html templates/soccer/match_edit.html soccer/tests/test_match_referee_views.py
git commit -F - <<'EOF'
feat(soccer): referees section on the match-edit page

Render a host-only "Referees" section on the match-edit page: current
assignees with role and inline eligibility warnings plus a remove button,
and an add form (referee + role). Shown only when the viewer can enter
results, so an assigned referee editing their own match does not see it.
EOF
```

---

## Self-Review

**Spec coverage:**
- UX host-only section on match page → Task 5. ✅
- Assign with role, multiple referees per match → Tasks 2/4/5 (role select, no single-referee constraint). ✅
- Relax windows, warn on rest; hard guards block → Tasks 1 (warnings) + 2 (guards). ✅
- `bulk_create` escape hatch, `clean()` untouched → Task 2. ✅
- Routes/views host-gated via `EditorRequiredMixin` → Task 4 (+ 403 test). ✅
- `assignable_referees`, `remove_referee` → Task 3. ✅
- Terminal matches out of scope → only `match_edit.html` touched (Task 5). ✅
- Testing: service, permissions, integration → Tasks 1–5 tests; regression sweep Task 5 Step 5. ✅

**Placeholder scan:** none — every step has concrete code/commands.

**Type consistency:** `assign_referee(match, referee, role)`, `assignment_warnings(match, referee) -> list[str]`, `assignable_referees(match) -> QuerySet`, `remove_referee(match, mr_pk) -> bool`, `AssignmentError` — used identically across Tasks 2–5. Context keys `can_assign` / `referee_section` defined in Task 5 view and consumed by the Task 5 template. Role values use `MatchReferee.Role` (`"main"/"assistant"/"reserve"`) consistently.
