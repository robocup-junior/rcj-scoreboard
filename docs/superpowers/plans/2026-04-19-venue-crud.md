# Venue + VenueAvailability CRUD Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship issue #13 — per-league HTML CRUD for `core.Venue` plus per-venue availability-window CRUD, backed by a new `soccer.VenueAvailability` model. Host-only mutations; editor/public reads follow the Team pattern.

**Architecture:** Class-based views in a new `core/venue_views.py`, reusing `HostRequiredMixin`, `PublicOrMemberMixin`, and `_LeagueScopedMixin` from #9 / #11. A new `_VenueScopedMixin` (in the same module) scopes per-venue sub-resources through `league.venues`, so universal (empty-M2M) and multi-league venues remain admin-only and URL tampering 404s. Two new forms in `core/forms.py` — `VenueForm` (ModelForm over `core.Venue`, hides the `leagues` M2M; view pins it to the URL league on create) and `VenueAvailabilityForm` (ModelForm over `soccer.VenueAvailability`, raises `ValidationError` when `ends_at <= starts_at`, appends a non-blocking warning to `form.warnings` when `date` falls outside the tournament window; the view surfaces warnings via `messages.WARNING`). One new migration in `soccer/` adds the `VenueAvailability` table with a DB `CheckConstraint(ends_at > starts_at)` and a `(venue, date)` index. The tournament-level "Venues" nav entry is removed; the League detail page gains a "Venues" link alongside the existing "Teams" link.

**Tech Stack:** Django 6.0, pytest-django, factory-boy, Bootstrap 5.3 (CDN), `uv` package manager, Python 3.14.

**Parent spec:** `docs/superpowers/specs/2026-04-19-venue-crud-design.md`

---

## File Structure

| File | Role |
|---|---|
| `soccer/models.py` | Append `VenueAvailability` model |
| `soccer/admin.py` | Register `VenueAvailability` admin |
| `soccer/migrations/0004_venueavailability.py` | New — auto-generated |
| `soccer/tests/factories.py` | Append `VenueAvailabilityFactory` |
| `soccer/tests/test_venue_availability_models.py` | New — 4 model tests |
| `soccer/tests/test_admin.py` | Extend with 1 admin smoke test |
| `core/forms.py` | Append `VenueForm` and `VenueAvailabilityForm` |
| `core/venue_views.py` | New — 8 views + `_VenueScopedMixin` |
| `core/tournament_urls.py` | Append 8 URL patterns |
| `core/tournament_views.py` | Remove disabled `Venues` nav entry |
| `core/tests/test_venue_forms.py` | New — 3 form tests |
| `core/tests/test_venue_views.py` | New — venue + availability view tests |
| `templates/venue/list.html` | New — per-league venue table |
| `templates/venue/form.html` | New — shared create/edit form |
| `templates/venue/detail.html` | New — venue metadata + availability list |
| `templates/venue/delete.html` | New — single-button confirm |
| `templates/venue/availability_form.html` | New — shared create/edit form |
| `templates/venue/availability_delete.html` | New — single-button confirm |
| `templates/league/detail.html` | Add "Venues" link alongside Teams |

**Commit plan:** ten commits, one per task. Each commit leaves the suite green.

---

## Task 1 — `VenueAvailability` model + migration + factory

**Files:**
- Modify: `soccer/models.py`
- Modify: `soccer/tests/factories.py`
- Create: `soccer/tests/test_venue_availability_models.py`
- Create: `soccer/migrations/0004_venueavailability.py` (auto-generated)

- [ ] **Step 1: Write the failing model tests**

Create `soccer/tests/test_venue_availability_models.py`:

```python
"""Tests for soccer.VenueAvailability model (#13)."""

import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import VenueFactory
from soccer.models import VenueAvailability
from soccer.tests.factories import VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


def test_factory_creates_cleanly():
    va = VenueAvailabilityFactory()
    assert va.pk is not None
    assert va.created_at is not None
    assert va.starts_at < va.ends_at


def test_ends_at_must_be_after_starts_at_raises_integrity_error():
    """DB CheckConstraint catches bulk callers bypassing form validation."""
    va = VenueAvailabilityFactory()
    with pytest.raises(IntegrityError):
        VenueAvailability.objects.filter(pk=va.pk).update(
            ends_at=va.starts_at
        )


def test_multiple_windows_on_same_venue_date_coexist():
    """Parent spec §9: multiple windows per (venue, date) are allowed."""
    venue = VenueFactory()
    d = venue.tournament.start_date
    VenueAvailabilityFactory(
        venue=venue, date=d,
        starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
    )
    VenueAvailabilityFactory(
        venue=venue, date=d,
        starts_at=datetime.time(14, 0), ends_at=datetime.time(18, 0),
    )
    assert venue.availability.count() == 2


def test_venue_delete_cascades_availability():
    venue = VenueFactory()
    VenueAvailabilityFactory(venue=venue)
    VenueAvailabilityFactory(venue=venue)
    assert VenueAvailability.objects.filter(venue=venue).count() == 2
    venue.delete()
    assert VenueAvailability.objects.filter(venue_id=venue.pk).count() == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_venue_availability_models.py -v`
Expected: ImportError (or `AttributeError`) — neither `VenueAvailability` nor `VenueAvailabilityFactory` exists yet.

- [ ] **Step 3: Add the `VenueAvailability` model**

Append to `soccer/models.py` (after `SoccerStageConfig`):

```python
class VenueAvailability(models.Model):
    """One availability window for a venue on a specific date.

    Multiple windows per (venue, date) are allowed (e.g. a morning/
    afternoon split around a lunch break). ``starts_at`` and
    ``ends_at`` are naive times interpreted in
    ``venue.tournament.timezone`` on the associated ``date`` (parent
    spec §11). Cross-midnight windows are rejected by
    ``ends_at > starts_at``; real cross-midnight cases split into two
    rows on adjacent dates.
    """

    venue = models.ForeignKey(
        "core.Venue",
        on_delete=models.CASCADE,
        related_name="availability",
    )
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["venue", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_venueavailability_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["venue", "date"],
                name="soccer_venueavail_venue_date_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.venue} {self.date} "
            f"{self.starts_at}-{self.ends_at}"
        )
```

- [ ] **Step 4: Add `VenueAvailabilityFactory`**

Append to `soccer/tests/factories.py`:

```python
import datetime

from core.tests.factories import VenueFactory


class VenueAvailabilityFactory(factory.django.DjangoModelFactory):
    """Builds a ``VenueAvailability`` inside the venue's tournament
    window so tests that do not care about dates never accidentally
    trip the outside-range warning."""

    class Meta:
        model = "soccer.VenueAvailability"

    venue = factory.SubFactory(VenueFactory)
    date = factory.LazyAttribute(lambda o: o.venue.tournament.start_date)
    starts_at = datetime.time(9, 0)
    ends_at = datetime.time(12, 0)
```

Note: `import datetime` may already exist elsewhere in the file; add only if missing. `VenueFactory` import is new — put it in the existing import block at the top.

- [ ] **Step 5: Generate the migration**

Run: `uv run manage.py makemigrations soccer`
Expected output names: `soccer/migrations/0004_venueavailability.py`.
Verify the generated file contains the `CheckConstraint` and the `Index`, and that its `dependencies` list includes `("core", "0009_team_venue_stageentry")`. If `dependencies` is missing the core entry, add it by hand — the cross-app FK to `core.Venue` requires it.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_venue_availability_models.py -v`
Expected: all 4 tests pass.

- [ ] **Step 7: Commit**

```bash
git add soccer/models.py soccer/tests/factories.py \
        soccer/tests/test_venue_availability_models.py \
        soccer/migrations/0004_venueavailability.py
git commit -F - <<'EOF'
feat(soccer): add VenueAvailability model (#13)

Previously there was no way to record when a venue is usable on a
given date; this commit adds the VenueAvailability model that the
auto-placer (#26) will consume.

- `ends_at > starts_at` CheckConstraint catches bulk callers that
  bypass form validation
- Index on (venue, date) matches the scheduler hot path
- CASCADE from Venue — availability rows are meaningless without
  the venue
- Multiple windows per (venue, date) allowed (parent spec §9);
  cross-midnight windows are rejected and should split across dates
EOF
```

---

## Task 2 — Admin registration + smoke test

**Files:**
- Modify: `soccer/admin.py`
- Modify: `soccer/tests/test_admin.py`

- [ ] **Step 1: Write the failing admin smoke tests**

Append to `soccer/tests/test_admin.py`:

```python
# ---------------------------------------------------------------------------
# VenueAvailability admin — smoke tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venueavailability_changelist_loads(admin_client):
    VenueAvailabilityFactory.create_batch(3)
    response = admin_client.get(
        reverse("admin:soccer_venueavailability_changelist")
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_venueavailability_add_form_loads(admin_client):
    response = admin_client.get(
        reverse("admin:soccer_venueavailability_add")
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_venueavailability_change_form_loads(admin_client):
    va = VenueAvailabilityFactory()
    response = admin_client.get(
        reverse("admin:soccer_venueavailability_change", args=[va.pk])
    )
    assert response.status_code == 200
```

Also add to the existing import block at the top of the file:

```python
from soccer.tests.factories import SoccerStageConfigFactory, VenueAvailabilityFactory
```

(Replace the existing `from soccer.tests.factories import SoccerStageConfigFactory` line.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_admin.py -v -k venueavailability`
Expected: `NoReverseMatch` — no admin URL exists because `VenueAvailability` is not registered.

- [ ] **Step 3: Register the admin**

Append to `soccer/admin.py`:

```python
from soccer.models import SoccerStageConfig, VenueAvailability  # update existing import


@admin.register(VenueAvailability)
class VenueAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("venue", "date", "starts_at", "ends_at")
    list_filter = ("venue__tournament", "venue")
    list_select_related = ("venue", "venue__tournament")
    search_fields = ("venue__name", "venue__short_name")
    autocomplete_fields = ("venue",)
    readonly_fields = ("created_at",)
```

Update the existing `from soccer.models import SoccerStageConfig` import to include `VenueAvailability`.

- [ ] **Step 4: Check `VenueAdmin` exposes autocomplete**

The `VenueAvailabilityAdmin.autocomplete_fields = ("venue",)` requires `VenueAdmin` (in `core/admin.py`) to declare `search_fields`. Verify:

Run: `uv run pytest soccer/tests/test_admin.py -v -k venueavailability`
Expected: all three tests pass.

If the admin `venue` autocomplete fails with "missing `search_fields`", open `core/admin.py` and confirm `VenueModelAdmin` already has `search_fields = ("name", "short_name", "tournament__name")` (it does per the #7 spec). Nothing to change in that case.

- [ ] **Step 5: Commit**

```bash
git add soccer/admin.py soccer/tests/test_admin.py
git commit -F - <<'EOF'
feat(soccer): register VenueAvailability admin (#13)

Previously the new model had no admin surface; this commit adds a
ModelAdmin with list/filter/autocomplete wiring and three smoke
tests for changelist / add / change views.

- autocomplete on `venue` (VenueAdmin already exposes search_fields
  per the #7 spec)
- list_select_related reaches tournament to avoid N+1 on the
  changelist filter rendering
- readonly `created_at`
EOF
```

---

## Task 3 — `VenueForm` + `VenueAvailabilityForm`

**Files:**
- Modify: `core/forms.py`
- Create: `core/tests/test_venue_forms.py`

- [ ] **Step 1: Write the failing form tests**

Create `core/tests/test_venue_forms.py`:

```python
"""Tests for VenueForm and VenueAvailabilityForm (#13)."""

import datetime

import pytest

from core.forms import VenueAvailabilityForm, VenueForm
from core.tests.factories import LeagueFactory, TournamentFactory, VenueFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# VenueForm
# ---------------------------------------------------------------------------


def test_venue_form_saves_with_tournament_pinned_from_league():
    league = LeagueFactory()
    form = VenueForm(
        data={"name": "Field 01", "short_name": "F1"}, league=league
    )
    assert form.is_valid(), form.errors
    venue = form.save()
    assert venue.tournament_id == league.tournament_id


def test_venue_form_duplicate_name_surfaces_as_form_error():
    league = LeagueFactory()
    VenueFactory(tournament=league.tournament, name="Field 01")
    form = VenueForm(
        data={"name": "Field 01", "short_name": "F1"}, league=league
    )
    assert not form.is_valid()
    assert "name" in form.errors


# ---------------------------------------------------------------------------
# VenueAvailabilityForm
# ---------------------------------------------------------------------------


def _inside_range_date(venue):
    return venue.tournament.start_date


def _outside_range_date(venue):
    return venue.tournament.end_date + datetime.timedelta(days=3)


def test_availability_form_inside_range_has_no_warnings():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _inside_range_date(venue).isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert form.is_valid(), form.errors
    assert form.warnings == []


def test_availability_form_outside_range_adds_one_warning_but_is_valid():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _outside_range_date(venue).isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert form.is_valid(), form.errors
    assert len(form.warnings) == 1
    assert "outside the tournament window" in form.warnings[0]


def test_availability_form_rejects_ends_at_not_after_starts_at():
    venue = VenueFactory()
    form = VenueAvailabilityForm(
        data={
            "date": _inside_range_date(venue).isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        venue=venue,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_forms.py -v`
Expected: ImportError on `VenueForm` / `VenueAvailabilityForm`.

- [ ] **Step 3: Add forms to `core/forms.py`**

Append to `core/forms.py`:

```python
from core.models import Venue
from soccer.models import VenueAvailability


class VenueForm(forms.ModelForm):
    """Create or edit a venue.

    The ``leagues`` M2M is hidden from the form; the view pins it to
    the URL league on create and leaves it untouched on edit. The
    ``tournament`` FK is set here via ``league.tournament`` at
    ``__init__`` so ``validate_unique`` runs with ``(tournament,
    name)`` in scope and collisions surface as form errors rather
    than IntegrityError at save-time. Mirrors ``TeamForm``.
    """

    class Meta:
        model = Venue
        fields = ["name", "short_name"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._league = league
        if league is not None:
            self.instance.tournament = league.tournament

    def validate_unique(self):
        exclude = self._get_validation_exclusions()
        exclude.discard("tournament")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)


class VenueAvailabilityForm(forms.ModelForm):
    """Create or edit one availability window.

    Emits a non-blocking warning (not a ``ValidationError``) when
    ``date`` falls outside the tournament's
    ``start_date..end_date``. The view iterates ``form.warnings``
    after a successful save and pushes each message into Django's
    messages framework at WARNING level; save still succeeds.
    """

    class Meta:
        model = VenueAvailability
        fields = ["date", "starts_at", "ends_at"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, venue=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings: list[str] = []
        if venue is not None:
            self.instance.venue = venue
            self._tournament = venue.tournament
        else:
            self._tournament = None

    def clean(self):
        cleaned = super().clean()
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            raise forms.ValidationError(
                {"ends_at": "End time must be after start time."}
            )
        date = cleaned.get("date")
        if date and self._tournament is not None:
            t = self._tournament
            if date < t.start_date or date > t.end_date:
                self.warnings.append(
                    f"Date {date.isoformat()} is outside the "
                    f"tournament window "
                    f"({t.start_date.isoformat()} – "
                    f"{t.end_date.isoformat()}). The window will "
                    "still be saved."
                )
        return cleaned
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_forms.py -v`
Expected: all 5 tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/forms.py core/tests/test_venue_forms.py
git commit -F - <<'EOF'
feat(core): add VenueForm and VenueAvailabilityForm (#13)

Previously the new view module had no form layer to build on; this
commit adds VenueForm (ModelForm over core.Venue, hides the leagues
M2M and pins tournament via the URL league) and
VenueAvailabilityForm (ModelForm over soccer.VenueAvailability, with
ends_at > starts_at validation and non-blocking warnings when date
falls outside the tournament window).

- VenueForm.validate_unique keeps (tournament, name) in scope so
  collisions surface as form errors, mirroring TeamForm
- VenueAvailabilityForm.warnings is a plain list; the view surfaces
  entries via Django's messages framework on successful save
- ValidationError on ends_at == starts_at (equal-time edge covered);
  DB CheckConstraint is the belt-and-braces
EOF
```

---

## Task 4 — `_VenueScopedMixin` + venue read views + URL routes

**Files:**
- Create: `core/venue_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/venue/list.html`
- Create: `templates/venue/detail.html`
- Create: `core/tests/test_venue_views.py`

This task adds the shared mixin, `VenueListView`, `VenueDetailView`, the URL routing for all eight endpoints (so later tasks can plug views in without touching URLs), and the two read templates. Mutating views are stubbed as placeholders imported from this module and filled in by Tasks 5–9.

- [ ] **Step 1: Write the failing read-view tests**

Create `core/tests/test_venue_views.py`:

```python
"""Tests for Venue + VenueAvailability CRUD views (#13)."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VenueFactory,
)
from soccer.tests.factories import VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


def _list_url(t, league):
    return reverse(
        "tournament:venue_list",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )


def _detail_url(t, league, venue):
    return reverse(
        "tournament:venue_detail",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def _make_pinned_venue(league, **kwargs):
    """Create a venue and pin it to ``league`` via the M2M — the per-
    league views only see venues whose M2M includes the URL league."""
    venue = VenueFactory(tournament=league.tournament, **kwargs)
    venue.leagues.set([league])
    return venue


# ---------------------------------------------------------------------------
# VenueListView — read visibility
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league, name="Field 01")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Field 01" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league)
    response = client.get(_list_url(t, league))
    assert response.status_code == 404


def test_list_view_editor_sees_list(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200


def test_list_view_hides_universal_and_other_league_venues(client):
    """Per Q4/Q3a: the per-league list only shows venues whose M2M
    includes this league. Universal venues (empty M2M) and other-
    league venues are invisible here."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    _make_pinned_venue(ir, name="IR Field")
    VenueFactory(tournament=t, name="Universal")
    _make_pinned_venue(vis, name="VIS Field")
    response = client.get(_list_url(t, ir))
    assert response.status_code == 200
    assert b"IR Field" in response.content
    assert b"Universal" not in response.content
    assert b"VIS Field" not in response.content


# ---------------------------------------------------------------------------
# VenueDetailView — basic render + cross-league tampering
# ---------------------------------------------------------------------------


def test_detail_view_renders_venue(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league, name="Field 07")
    response = client.get(_detail_url(t, league, venue))
    assert response.status_code == 200
    assert b"Field 07" in response.content


def test_detail_view_cross_league_tampering_404s(client):
    """A venue pinned to VIS is invisible under an IR URL."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    venue = _make_pinned_venue(vis)
    response = client.get(_detail_url(t, ir, venue))
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v`
Expected: `NoReverseMatch` — URL names like `tournament:venue_list` do not exist yet.

- [ ] **Step 3: Create `core/venue_views.py` with the mixin and read views**

Create the file:

```python
"""HTML class-based views for Venue + VenueAvailability CRUD (#13).

Read views use ``PublicOrMemberMixin`` so editors and anonymous
viewers of public tournaments can see which venues exist. All
mutating views use ``HostRequiredMixin`` — per Phase 1 policy (see
memory: feedback_editor_role_phase1.md), editors are scorekeeper-only
and cannot manage venues.

Every view composes ``_LeagueScopedMixin`` (from #11) to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg. Venue-scoped
views additionally compose ``_VenueScopedMixin`` (below) to resolve
``self.get_venue()`` from the ``<pk>`` kwarg, scoped through
``league.venues`` so universal (empty-M2M) and multi-league venues
are invisible here — they live in admin.
"""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import VenueAvailabilityForm, VenueForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import Venue
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class _VenueScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_venue()`` resolving the venue from ``<pk>``.

    Scopes through ``self.get_league().venues`` (reverse M2M from
    League) so a venue whose ``leagues`` M2M does not include the URL
    league 404s — universal and multi-league venues live in admin.

    Does NOT override dispatch: keeps the mixin safe to drop into any
    order in the bases list, matching ``_LeagueScopedMixin``'s
    contract.
    """

    venue_url_kwarg = "pk"

    def get_venue(self) -> Venue:
        if not hasattr(self, "_venue_cache"):
            self._venue_cache = get_object_or_404(
                self.get_league().venues,
                pk=self.kwargs[self.venue_url_kwarg],
            )
        return self._venue_cache


class VenueListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Per-league venue list. Host-only chrome gated on ``can_edit``."""

    template_name = "venue/list.html"
    context_object_name = "venues"

    def get_queryset(self):
        return self.get_league().venues.prefetch_related("availability")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(
            self.request.user, self.tournament
        )
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class VenueDetailView(PublicOrMemberMixin, _VenueScopedMixin, TemplateView):
    """Venue metadata + its availability list. Host-only add/edit/
    delete chrome is template-gated on ``can_edit``."""

    template_name = "venue/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        venue = self.get_venue()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = venue
        ctx["availability"] = venue.availability.order_by("date", "starts_at")
        ctx["can_edit"] = can_edit_tournament(
            self.request.user, self.tournament
        )
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


# Mutating views are added by Tasks 5–9.
```

- [ ] **Step 4: Add URL routes**

Append to `core/tournament_urls.py` after the existing `team_import_confirm` path (inside the `urlpatterns = [...]` list):

```python
    # --- Venues (per-league) --------------------------------------------
    path(
        "leagues/<str:abbrev>/venues/",
        venue_views.VenueListView.as_view(),
        name="venue_list",
    ),
    path(
        "leagues/<str:abbrev>/venues/new/",
        venue_views.VenueCreateView.as_view(),
        name="venue_create",
    ),
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/",
        venue_views.VenueDetailView.as_view(),
        name="venue_detail",
    ),
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/edit/",
        venue_views.VenueUpdateView.as_view(),
        name="venue_edit",
    ),
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/delete/",
        venue_views.VenueDeleteView.as_view(),
        name="venue_delete",
    ),
    # --- Availability (per-venue sub-resource) --------------------------
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/availability/new/",
        venue_views.AvailabilityCreateView.as_view(),
        name="availability_create",
    ),
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/availability/<int:aid>/edit/",
        venue_views.AvailabilityUpdateView.as_view(),
        name="availability_edit",
    ),
    path(
        "leagues/<str:abbrev>/venues/<int:pk>/availability/<int:aid>/delete/",
        venue_views.AvailabilityDeleteView.as_view(),
        name="availability_delete",
    ),
```

Update the import block at the top to include `venue_views`:

```python
from core import league_views, team_import_views, team_views, tournament_views, venue_views
```

Because `venue_views` does not yet expose `VenueCreateView` / `VenueUpdateView` / `VenueDeleteView` / `AvailabilityCreateView` / `AvailabilityUpdateView` / `AvailabilityDeleteView`, add temporary stub classes at the bottom of `core/venue_views.py` so imports resolve:

```python
# --- Stub views filled in by Tasks 5–9 ------------------------------------
# These placeholders exist so tournament_urls.py can wire up routes now;
# later tasks replace each stub with its real implementation.

class VenueCreateView(HostRequiredMixin, _LeagueScopedMixin, TemplateView):
    template_name = "venue/form.html"  # overridden in Task 5


class VenueUpdateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/form.html"  # overridden in Task 5


class VenueDeleteView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/delete.html"  # overridden in Task 6


class AvailabilityCreateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_form.html"  # overridden in Task 7


class AvailabilityUpdateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_form.html"  # overridden in Task 8


class AvailabilityDeleteView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_delete.html"  # overridden in Task 9
```

- [ ] **Step 5: Create the read templates**

Create `templates/venue/list.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:venue_create' slug=tournament.slug abbrev=league.abbrev %}">New venue</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<h2 class="h4 mb-3">Venues — {{ league.abbrev }}</h2>

{% if venues %}
  <table class="table table-sm align-middle">
    <thead>
      <tr>
        <th scope="col">Name</th>
        <th scope="col">Short</th>
        <th scope="col" class="text-end">Windows</th>
        {% if can_edit %}<th scope="col" class="text-end">Actions</th>{% endif %}
      </tr>
    </thead>
    <tbody>
      {% for venue in venues %}
        <tr>
          <td>
            <a href="{% url 'tournament:venue_detail' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">{{ venue.name }}</a>
          </td>
          <td><code>{{ venue.short_name }}</code></td>
          <td class="text-end">{{ venue.availability.all|length }}</td>
          {% if can_edit %}
            <td class="text-end">
              <span class="btn-group btn-group-sm">
                <a class="btn btn-outline-secondary"
                   href="{% url 'tournament:venue_edit' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Edit</a>
                <a class="btn btn-outline-danger"
                   href="{% url 'tournament:venue_delete' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Delete</a>
              </span>
            </td>
          {% endif %}
        </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <p class="text-muted">
    No venues yet.
    {% if can_edit %}
      <a href="{% url 'tournament:venue_create' slug=tournament.slug abbrev=league.abbrev %}">Add one.</a>
    {% endif %}
  </p>
{% endif %}
{% endblock %}
```

Create `templates/venue/detail.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-outline-primary btn-sm me-2"
       href="{% url 'tournament:venue_edit' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Edit</a>
    <a class="btn btn-outline-danger btn-sm"
       href="{% url 'tournament:venue_delete' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Delete</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ venue.name }} <small class="text-muted">({{ venue.short_name }})</small></h2>

<div class="d-flex justify-content-between align-items-center mt-4 mb-2">
  <h3 class="h5 mb-0">Availability</h3>
  {% if can_edit %}
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:availability_create' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">+ Add window</a>
  {% endif %}
</div>

{% if availability %}
  <table class="table table-sm align-middle">
    <thead>
      <tr>
        <th scope="col">Date</th>
        <th scope="col">Starts</th>
        <th scope="col">Ends</th>
        {% if can_edit %}<th scope="col" class="text-end">Actions</th>{% endif %}
      </tr>
    </thead>
    <tbody>
      {% for window in availability %}
        <tr>
          <td>{{ window.date|date:"Y-m-d" }}</td>
          <td>{{ window.starts_at|time:"H:i" }}</td>
          <td>{{ window.ends_at|time:"H:i" }}</td>
          {% if can_edit %}
            <td class="text-end">
              <span class="btn-group btn-group-sm">
                <a class="btn btn-outline-secondary"
                   href="{% url 'tournament:availability_edit' slug=tournament.slug abbrev=league.abbrev pk=venue.pk aid=window.pk %}">Edit</a>
                <a class="btn btn-outline-danger"
                   href="{% url 'tournament:availability_delete' slug=tournament.slug abbrev=league.abbrev pk=venue.pk aid=window.pk %}">Delete</a>
              </span>
            </td>
          {% endif %}
        </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <p class="text-muted">
    No availability yet.
    {% if can_edit %}Add at least one window before the schedule runs.{% endif %}
  </p>
{% endif %}
{% endblock %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v`
Expected: 5 tests pass (the read-view tests plus detail-render + cross-league 404). Mutating-view tests will be added by later tasks.

- [ ] **Step 7: Commit**

```bash
git add core/venue_views.py core/tournament_urls.py \
        templates/venue/list.html templates/venue/detail.html \
        core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add Venue read views + URL routes (#13)

Previously there was no HTML surface for venues; this commit adds
VenueListView, VenueDetailView, the _VenueScopedMixin that scopes
per-venue URLs through league.venues, and all eight URL routes for
the venue + availability CRUD tree.

- Per-league list: only venues whose leagues M2M includes the URL
  league appear; universal (empty-M2M) venues stay admin-only per
  the design decision in the spec's Q3a/Q4
- Detail page lists availability windows sorted by (date,
  starts_at); host-only chrome gated on can_edit
- Mutating views are stubbed as TemplateViews so URL routes resolve;
  Tasks 5–9 replace each stub with its real implementation
EOF
```

---

## Task 5 — `VenueCreateView` + `VenueUpdateView` + form template

**Files:**
- Modify: `core/venue_views.py`
- Create: `templates/venue/form.html`
- Modify: `core/tests/test_venue_views.py`

- [ ] **Step 1: Write the failing create/update tests**

Append to `core/tests/test_venue_views.py`:

```python
# ---------------------------------------------------------------------------
# VenueCreateView
# ---------------------------------------------------------------------------


def _create_url(t, league):
    return reverse(
        "tournament:venue_create",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )


def _host(t):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.HOST
    )
    return user


def _editor(t):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    return user


def test_venue_create_host_happy_path(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 302
    venue = t.venues.get(name="Field 01")
    assert list(venue.leagues.values_list("pk", flat=True)) == [league.pk]


def test_venue_create_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_editor(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 403


def test_venue_create_duplicate_name_surfaces_form_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    VenueFactory(tournament=t, name="Field 01")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 200  # re-render with form error
    assert response.context["form"].errors.get("name")


# ---------------------------------------------------------------------------
# VenueUpdateView
# ---------------------------------------------------------------------------


def _edit_url(t, league, venue):
    return reverse(
        "tournament:venue_edit",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def test_venue_update_preserves_admin_set_multi_league(client):
    """Admin-created multi-league venues must survive an edit from
    the per-league UI: the view MUST NOT re-assign venue.leagues on
    edit."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    venue = VenueFactory(tournament=t, name="Shared")
    venue.leagues.set([ir, vis])
    client.force_login(_host(t))
    response = client.post(
        _edit_url(t, ir, venue),
        data={"name": "Shared Renamed", "short_name": "SR"},
    )
    assert response.status_code == 302
    venue.refresh_from_db()
    assert venue.name == "Shared Renamed"
    assert set(venue.leagues.values_list("pk", flat=True)) == {ir.pk, vis.pk}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v -k "create or update"`
Expected: the POSTs return 200 (the stub TemplateView renders the form template which does not exist yet) or TemplateDoesNotExist. Either way, tests fail.

- [ ] **Step 3: Replace stubs with real create/update views**

In `core/venue_views.py`, **replace** the `VenueCreateView` and `VenueUpdateView` stubs with:

```python
class VenueCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new venue pinned to the URL league.

    Follows TeamCreateView's race-safety pattern: ``validate_unique``
    catches the common (tournament, name) collision before save;
    concurrent inserts that both pass validation hit IntegrityError
    at commit and are converted into a field-level form error.

    After save, ``venue.leagues = [url_league]`` is set inside the
    same atomic block — this is how the per-league UI pins a new
    venue to exactly one league (per Q4: universal and multi-league
    venues are admin-only).
    """

    form_class = VenueForm
    template_name = "venue/form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New venue in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                self.object.leagues.set([self.get_league()])
        except IntegrityError:
            form.add_error(
                "name",
                "A venue with this name already exists in this "
                "tournament. Try a different name.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:venue_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class VenueUpdateView(HostRequiredMixin, _VenueScopedMixin, UpdateView):
    """Edit a venue. Host-only.

    Scoped through ``_VenueScopedMixin`` so cross-league URL tampering
    404s. ``venue.leagues`` is intentionally NOT re-assigned here —
    admin-created multi-league or universal venues survive an edit
    from the per-league UI unchanged.
    """

    form_class = VenueForm
    template_name = "venue/form.html"
    pk_url_kwarg = "pk"

    def get_object(self, queryset=None):
        return self.get_venue()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit venue: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.object.pk,
            },
        )

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "name",
                "A venue with this name already exists in this "
                "tournament. Try a different name.",
            )
            return self.form_invalid(form)
```

- [ ] **Step 4: Create the shared form template**

Create `templates/venue/form.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ form_title }}</h2>
<form method="post" novalidate>
  {% csrf_token %}
  {% if form.non_field_errors %}
    <div class="alert alert-danger" role="alert">
      {{ form.non_field_errors }}
    </div>
  {% endif %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">{{ submit_label }}</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:venue_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v`
Expected: all read + create/update tests pass.

- [ ] **Step 6: Commit**

```bash
git add core/venue_views.py templates/venue/form.html core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add Venue create/update views (#13)

Previously venue create/update were stubs; this commit replaces them
with real CreateView/UpdateView pairs and the shared form template.

- CreateView pins `venue.leagues = [url_league]` inside the same
  atomic block as the save; race-safety mirrors TeamCreateView
- UpdateView deliberately does NOT re-assign `leagues` — admin-set
  multi-league and universal venues survive per-league edits
- Duplicate (tournament, name) surfaces as a `name` field error on
  re-render, not a 500
EOF
```

---

## Task 6 — `VenueDeleteView` + delete template

**Files:**
- Modify: `core/venue_views.py`
- Create: `templates/venue/delete.html`
- Modify: `core/tests/test_venue_views.py`

- [ ] **Step 1: Write the failing delete tests**

Append to `core/tests/test_venue_views.py`:

```python
# ---------------------------------------------------------------------------
# VenueDeleteView
# ---------------------------------------------------------------------------


def _delete_url(t, league, venue):
    return reverse(
        "tournament:venue_delete",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def test_venue_delete_host_happy_path(client):
    from core.models import Venue

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league, name="To Delete")
    client.force_login(_host(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 302
    assert not Venue.objects.filter(pk=venue.pk).exists()


def test_venue_delete_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_editor(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 403


def test_venue_delete_cascades_availability(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    VenueAvailabilityFactory(venue=venue)
    VenueAvailabilityFactory(venue=venue)
    client.force_login(_host(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 302
    assert venue.tournament.venues.filter(pk=venue.pk).count() == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v -k delete`
Expected: 405 or TemplateDoesNotExist — the stub TemplateView does not accept POST.

- [ ] **Step 3: Replace the `VenueDeleteView` stub with the real view**

Replace the `VenueDeleteView` stub in `core/venue_views.py`:

```python
class VenueDeleteView(HostRequiredMixin, _VenueScopedMixin, DeleteView):
    """Delete a venue. Host-only. Single-button confirmation.

    Scoped through ``_VenueScopedMixin`` so cross-league URL tampering
    404s. No typed-name gate (Q3): venue has no PROTECTed children in
    Phase 1 — ``VenueAvailability`` CASCADEs, and the eventual
    ``Match.venue`` FK is ``SET_NULL`` per parent spec §5.1.

    HTTP ``DELETE`` is stripped from ``http_method_names`` for the
    same reason Team / League / Stage delete strip it: Django's
    ``DeletionMixin.delete()`` is wired to ``View.dispatch`` indepen-
    dently of ``post()``, so leaving it enabled would let an
    authenticated host with a CSRF token bypass the confirmation page
    with a raw ``DELETE /.../venues/<pk>/delete/``.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "venue/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "venue"

    def get_object(self, queryset=None):
        return self.get_venue()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["availability_count"] = self.object.availability.count()
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )
```

- [ ] **Step 4: Create the delete template**

Create `templates/venue/delete.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Delete venue: {{ venue.name }}</h2>

<div class="alert alert-warning">
  <strong>This action cannot be undone.</strong>
  {% if availability_count %}
    This venue has {{ availability_count }} availability window(s);
    they will be removed along with the venue.
  {% else %}
    This venue has no availability windows.
  {% endif %}
</div>

<form method="post" novalidate>
  {% csrf_token %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-danger">Delete venue</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:venue_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v`
Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add core/venue_views.py templates/venue/delete.html core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add VenueDeleteView (#13)

Previously venue delete was a stub; this commit adds the real
DeleteView with single-button confirmation, the matching template,
and three tests.

- No typed-name gate (Q3): availability CASCADEs, no PROTECTed
  children in Phase 1; the eventual Match.venue FK is SET_NULL per
  parent spec §5.1
- HTTP DELETE is stripped so a host with a CSRF token cannot bypass
  the confirmation page via a raw DELETE request — same shape as
  Team/League/Stage delete
- Availability-window count is surfaced on the confirmation page
EOF
```

---

## Task 7 — `AvailabilityCreateView` + form template + warning messaging

**Files:**
- Modify: `core/venue_views.py`
- Create: `templates/venue/availability_form.html`
- Modify: `core/tests/test_venue_views.py`

- [ ] **Step 1: Write the failing availability-create tests**

Append to `core/tests/test_venue_views.py`:

```python
# ---------------------------------------------------------------------------
# AvailabilityCreateView
# ---------------------------------------------------------------------------


def _avail_create_url(t, league, venue):
    return reverse(
        "tournament:availability_create",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
        },
    )


def test_availability_create_host_inside_range_no_warning(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert venue.availability.count() == 1
    # Follow the redirect to check messages on the target request —
    # messages are consumed on read, so collect before they're shown.
    msgs = list(get_messages(response.wsgi_request))
    assert all(m.level_tag != "warning" for m in msgs)


def test_availability_create_host_outside_range_emits_warning(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    outside = t.end_date + datetime.timedelta(days=3)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": outside.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert venue.availability.count() == 1
    msgs = list(get_messages(response.wsgi_request))
    warnings = [m for m in msgs if m.level_tag == "warning"]
    assert len(warnings) == 1
    assert "outside the tournament window" in str(warnings[0])


def test_availability_create_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_editor(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 403
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v -k availability_create`
Expected: 405 or TemplateDoesNotExist — the stub does not accept POST.

- [ ] **Step 3: Replace the `AvailabilityCreateView` stub**

Replace the `AvailabilityCreateView` stub in `core/venue_views.py`:

```python
class AvailabilityCreateView(HostRequiredMixin, _VenueScopedMixin, CreateView):
    """Create one availability window for the scoped venue.

    On successful save, any non-blocking warnings collected by the
    form are pushed into Django's messages framework at WARNING
    level. The redirect target (venue detail) renders them via the
    messages include in ``templates/base.html``. The save still
    succeeds — warnings are informational, not errors.
    """

    form_class = VenueAvailabilityForm
    template_name = "venue/availability_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["venue"] = self.get_venue()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New window for {self.get_venue().name}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        self.object = form.save()
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return redirect(
            "tournament:venue_detail",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=self.get_venue().pk,
        )
```

- [ ] **Step 4: Create the availability form template**

Create `templates/venue/availability_form.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ form_title }}</h2>
<form method="post" novalidate>
  {% csrf_token %}
  {% if form.non_field_errors %}
    <div class="alert alert-danger" role="alert">
      {{ form.non_field_errors }}
    </div>
  {% endif %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">{{ submit_label }}</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:venue_detail' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v -k availability_create`
Expected: 3 tests pass.

- [ ] **Step 6: Commit**

```bash
git add core/venue_views.py templates/venue/availability_form.html \
        core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add AvailabilityCreateView (#13)

Previously availability had no create surface; this commit adds the
CreateView, the shared availability form template, and three tests
(inside-range no warning, outside-range emits one messages.WARNING,
editor forbidden).

- Non-blocking warnings: the form collects them in `form.warnings`;
  the view pushes each into Django's messages framework at WARNING
  level and redirects. The save succeeds regardless.
- Warning copy reads "outside the tournament window (start – end)";
  tests assert on that substring
EOF
```

---

## Task 8 — `AvailabilityUpdateView`

**Files:**
- Modify: `core/venue_views.py`
- Modify: `core/tests/test_venue_views.py`

- [ ] **Step 1: Write the failing update + cross-venue tampering tests**

Append to `core/tests/test_venue_views.py`:

```python
# ---------------------------------------------------------------------------
# AvailabilityUpdateView
# ---------------------------------------------------------------------------


def _avail_edit_url(t, league, venue, window):
    return reverse(
        "tournament:availability_edit",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
            "aid": window.pk,
        },
    )


def test_availability_update_host_happy_path(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_host(t))
    response = client.post(
        _avail_edit_url(t, league, venue, window),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "10:00",
            "ends_at": "11:30",
        },
    )
    assert response.status_code == 302
    window.refresh_from_db()
    assert window.starts_at == datetime.time(10, 0)
    assert window.ends_at == datetime.time(11, 30)


def test_availability_update_cross_venue_tampering_404s(client):
    """A window belonging to venue B is invisible under venue A's URL."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue_a = _make_pinned_venue(league, name="A")
    venue_b = _make_pinned_venue(league, name="B")
    window_b = VenueAvailabilityFactory(venue=venue_b)
    client.force_login(_host(t))
    response = client.get(_avail_edit_url(t, league, venue_a, window_b))
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v -k availability_update`
Expected: stub handling — 200 with wrong template or 405 on POST.

- [ ] **Step 3: Replace the `AvailabilityUpdateView` stub**

Replace the stub in `core/venue_views.py`:

```python
class AvailabilityUpdateView(HostRequiredMixin, _VenueScopedMixin, UpdateView):
    """Edit one availability window. Host-only.

    Scoped queryset is ``self.get_venue().availability.all()`` so a
    cross-venue ``aid`` tampering attempt 404s instead of editing
    the wrong row. Warning-surfacing mirrors AvailabilityCreateView.
    """

    form_class = VenueAvailabilityForm
    template_name = "venue/availability_form.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_venue().availability.all()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["venue"] = self.get_venue()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit window on {self.object.date}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_venue().pk,
            },
        )

    def form_valid(self, form):
        response = super().form_valid(form)
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return response
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v -k availability_update`
Expected: both tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/venue_views.py core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add AvailabilityUpdateView (#13)

Previously availability edit was a stub; this commit adds the
UpdateView with the same warning-surfacing flow as
AvailabilityCreateView and a cross-venue tampering guard.

- Queryset scoped to self.get_venue().availability.all() — a window
  under venue B is invisible under venue A's URL (404)
- aid is the URL kwarg for the window; pk remains reserved for the
  venue scoping mixin
EOF
```

---

## Task 9 — `AvailabilityDeleteView` + delete template

**Files:**
- Modify: `core/venue_views.py`
- Create: `templates/venue/availability_delete.html`
- Modify: `core/tests/test_venue_views.py`

- [ ] **Step 1: Write the failing availability-delete tests**

Append to `core/tests/test_venue_views.py`:

```python
# ---------------------------------------------------------------------------
# AvailabilityDeleteView
# ---------------------------------------------------------------------------


def _avail_delete_url(t, league, venue, window):
    return reverse(
        "tournament:availability_delete",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
            "aid": window.pk,
        },
    )


def test_availability_delete_host_happy_path(client):
    from soccer.models import VenueAvailability

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_host(t))
    response = client.post(_avail_delete_url(t, league, venue, window))
    assert response.status_code == 302
    assert not VenueAvailability.objects.filter(pk=window.pk).exists()


def test_availability_delete_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_editor(t))
    response = client.post(_avail_delete_url(t, league, venue, window))
    assert response.status_code == 403
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_venue_views.py -v -k availability_delete`
Expected: 405 or TemplateDoesNotExist.

- [ ] **Step 3: Replace the `AvailabilityDeleteView` stub**

Replace the stub in `core/venue_views.py`:

```python
class AvailabilityDeleteView(HostRequiredMixin, _VenueScopedMixin, DeleteView):
    """Delete one availability window. Host-only. Single-button.

    Strips HTTP DELETE for the same reason Team/League/Stage/Venue
    delete strips it: Django's DeletionMixin.delete() dispatches
    independently of post(), so leaving it enabled would bypass the
    confirmation page via raw DELETE + CSRF.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "venue/availability_delete.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_venue().availability.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_venue().pk,
            },
        )
```

- [ ] **Step 4: Create the availability delete template**

Create `templates/venue/availability_delete.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">
  Delete availability window on {{ window.date|date:"Y-m-d" }}
  ({{ window.starts_at|time:"H:i" }}–{{ window.ends_at|time:"H:i" }})
</h2>

<div class="alert alert-warning">
  <strong>This action cannot be undone.</strong>
  The venue will lose this window of availability.
</div>

<form method="post" novalidate>
  {% csrf_token %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-danger">Delete window</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:venue_detail' slug=tournament.slug abbrev=league.abbrev pk=venue.pk %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_venue_views.py -v`
Expected: every venue/availability view test passes.

- [ ] **Step 6: Commit**

```bash
git add core/venue_views.py templates/venue/availability_delete.html \
        core/tests/test_venue_views.py
git commit -F - <<'EOF'
feat(core): add AvailabilityDeleteView (#13)

Previously availability delete was a stub; this commit adds the
DeleteView, its single-button confirmation template, and two tests
(host happy path + editor forbidden).

- Queryset scoped to self.get_venue().availability.all()
- HTTP DELETE stripped — same shape as the other delete views
EOF
```

---

## Task 10 — Nav wiring: remove tournament "Venues"; add league-detail link

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `templates/league/detail.html`

This task has no new tests — the change is a one-line nav list edit and a one-button template edit. Existing nav rendering is covered by the tournament-dashboard tests; the removal is a simple visibility flip.

- [ ] **Step 1: Remove the tournament-level "Venues" nav entry**

In `core/tournament_views.py`, find the `_BASE_NAV_ITEMS` tuple and delete the line:

```python
    NavItem("Venues", None, False, tracking_issue=13),
```

- [ ] **Step 2: Add a "Venues" link to the league detail page**

In `templates/league/detail.html`, find the existing `<div class="mb-4">` that wraps the Teams button and extend it:

```html
<div class="mb-4 d-flex gap-2">
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Teams</a>
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:venue_list' slug=tournament.slug abbrev=league.abbrev %}">Venues</a>
</div>
```

- [ ] **Step 3: Run the full suite**

Run: `uv run pytest -x`
Expected: every test passes, including the tournament-dashboard nav tests (the "Venues" item is gone; the nav rendering is unchanged shape-wise — only one fewer row).

If any tournament-dashboard test fails with an assertion on a specific nav-item count or the exact text "Venues", fix it by updating the expected count / substring. Do not re-add the removed nav entry.

- [ ] **Step 4: Commit**

```bash
git add core/tournament_views.py templates/league/detail.html
git commit -F - <<'EOF'
feat(core): surface venues from league detail; drop tournament nav entry (#13)

Previously the tournament-level left-nav reserved a disabled
"Venues" entry; this commit removes it and adds a "Venues" link in
each league's detail page alongside the existing "Teams" link,
matching the per-league venue placement established in the #13
spec (Q3a).

- Tournament-level nav: `NavItem("Venues", None, False, ...)`
  removed from `_BASE_NAV_ITEMS`
- League detail: Teams + Venues buttons grouped in one row
EOF
```

---

## Done

After Task 10 commits, issue #13 is complete:

- `soccer.VenueAvailability` model + migration + admin
- Per-league Venue CRUD at `/t/<slug>/leagues/<abbrev>/venues/`
- Per-venue availability CRUD under each venue
- Host-only mutations, editor/public reads (parent spec §10)
- Cross-league and cross-venue URL tampering 404s
- Form warnings for out-of-range dates; `ends_at > starts_at`
  enforced in both form and DB
- Nav surface updated

Run: `uv run pytest` and verify the full suite is green.

Next issue unlocked: #26 (auto-placement algorithm).
