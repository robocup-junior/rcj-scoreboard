# League + Stage CRUD Views Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship issue #11 — HTML CRUD views for `core.League` and `core.Stage` (list, create, detail, update, delete, drag-drop reorder), plus `django-auditlog` registration for both models and a `_LeagueScopedMixin` helper that later tickets (#12 teams, #14 stage entries, #15 soccer stage config) will also consume.

**Architecture:** Class-based views in a new `core/league_views.py`, reusing `HostRequiredMixin` and `PublicOrMemberMixin` from #9 and #10. Nine new URL patterns appended to `core/tournament_urls.py` under the existing `app_name="tournament"`. Four new `ModelForm`s in `core/forms.py` — `StageCreateForm` imports stage-type constants from `soccer.models`, the first `core → soccer` import in the codebase (bounded to one file, documented). Reorder is a POST-JSON endpoint pair (one for leagues, one for stages per league) that validates the full ordered list, then reindexes inside a `transaction.atomic()` block using a two-pass pk-offset-sentinel / final-rank strategy compatible with both SQLite and PostgreSQL. Sortable.js is loaded once from jsDelivr in `base.html`; each list/detail template has an inline `<script>` that POSTs the new order with CSRF header.

**Tech Stack:** Django 6.0, django-auditlog 3.x, pytest-django, factory-boy, Bootstrap 5.3 (CDN), Sortable.js 1.15.x (CDN), `uv` package manager.

**Parent spec:** `docs/superpowers/specs/2026-04-18-league-stage-crud-views-design.md`

---

## File Structure

| File | Role |
|---|---|
| `core/models.py` | Append `auditlog.register(League)` and `auditlog.register(Stage)` at module bottom |
| `core/mixins.py` | Append `_LeagueScopedMixin` (subclass of `_TournamentScopedMixin`) |
| `core/forms.py` | Append `LeagueCreateForm`, `LeagueUpdateForm`, `StageCreateForm`, `StageUpdateForm` |
| `core/league_views.py` | New — all league + stage CBVs plus two reorder views |
| `core/tournament_urls.py` | Append ten new URL patterns |
| `core/tournament_views.py` | Update `_BASE_NAV_ITEMS` — flip Leagues to enabled, delete Stages entry |
| `templates/base.html` | Add one Sortable.js `<script>` tag after the Bootstrap bundle |
| `templates/league/list.html` | New — reorderable league list |
| `templates/league/detail.html` | New — league metadata + reorderable stages list |
| `templates/league/form.html` | New — shared create/edit form |
| `templates/league/delete.html` | New — typed-abbrev delete confirmation |
| `templates/stage/form.html` | New — shared create/edit form |
| `templates/stage/delete.html` | New — single-button delete confirmation |
| `core/tests/test_auditlog_registration.py` | Extend with League + Stage smoke tests |
| `core/tests/test_mixins.py` | New or append — tests for `_LeagueScopedMixin` |
| `core/tests/test_league_forms.py` | New — League + Stage form validation tests |
| `core/tests/test_league_views.py` | New — view permission + happy-path tests |
| `core/tests/test_stage_views.py` | New — view permission + happy-path tests |
| `core/tests/test_reorder.py` | New — reorder endpoint tests for both models |

**Commit plan:** fifteen commits, one per task. Each commit leaves the suite green.

---

## Task 1 — Audit-log registration for League and Stage

**Files:**
- Modify: `core/models.py`
- Modify: `core/tests/test_auditlog_registration.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_auditlog_registration.py`:

```python
from core.tests.factories import LeagueFactory, StageFactory


def test_creating_a_league_produces_an_audit_entry():
    league = LeagueFactory()
    entries = LogEntry.objects.get_for_object(league)
    assert entries.count() == 1
    assert entries.first().action == LogEntry.Action.CREATE


def test_updating_a_league_name_produces_an_audit_entry():
    league = LeagueFactory(name="Original")
    league.name = "Renamed"
    league.save()
    entries = LogEntry.objects.get_for_object(league)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) == 1
    assert "name" in update_entries[0].changes_dict


def test_creating_a_stage_produces_an_audit_entry():
    stage = StageFactory()
    entries = LogEntry.objects.get_for_object(stage)
    assert entries.count() == 1
    assert entries.first().action == LogEntry.Action.CREATE


def test_updating_a_stage_name_produces_an_audit_entry():
    stage = StageFactory(name="Original")
    stage.name = "Renamed"
    stage.save()
    entries = LogEntry.objects.get_for_object(stage)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) == 1
    assert "name" in update_entries[0].changes_dict
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_auditlog_registration.py -v`
Expected: the four new tests fail with `assert 0 == 1` — no LogEntry rows exist because the models are not registered yet. The three pre-existing Tournament tests still pass.

- [ ] **Step 3: Register both models in `core/models.py`**

Open `core/models.py`. At the very bottom of the file, find the existing block:

```python
# Audit-log registration (#10). Kept at module bottom so the import fires
# after Tournament is fully defined. #38 will extend this to other models.
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Tournament)  # noqa: E402
```

Replace with:

```python
# Audit-log registration. Kept at module bottom so the import fires
# after each target model class is fully defined.
#
# Tournament: issue #10.
# League, Stage: issue #11 — shrinks #38's scope by one model (Stage).
# Remaining #38 targets (Match, StageEntry, Team, Referee, ApiToken) are
# unchanged.
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Tournament)  # noqa: E402
auditlog.register(League)  # noqa: E402
auditlog.register(Stage)  # noqa: E402
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auditlog_registration.py -v`
Expected: 7 passed (3 original + 4 new).

Then run the full core test suite to confirm no regressions:

Run: `uv run pytest core/tests/ -q`
Expected: all pre-existing tests still pass, plus 4 new ones.

- [ ] **Step 5: Commit**

```bash
git add core/models.py core/tests/test_auditlog_registration.py
git commit -F - <<'EOF'
feat(core): register League and Stage with django-auditlog (#11)

Previously only Tournament was audited; this commit adds League
and Stage so every mutating view landing in #11 (create / update /
delete / reorder) produces a real audit trail, consistent with
§15.2 of the parent spec.

No migration: django-auditlog stores entries in its own table,
created in #10. The existing Tournament registration block is
widened with a comment explaining the #38 scope reduction.

- Append auditlog.register(League) and auditlog.register(Stage)
  at core/models.py module bottom
- Add 4 smoke tests covering create + update audit entries
  for both models in test_auditlog_registration.py
EOF
```

---

## Task 2 — Add `_LeagueScopedMixin` to `core/mixins.py`

**Files:**
- Modify: `core/mixins.py`
- Create: `core/tests/test_mixins_league_scoped.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_mixins_league_scoped.py`:

```python
"""Tests for _LeagueScopedMixin (issue #11).

The mixin adds a `get_league()` helper that resolves self.league from
the URL kwarg (case-insensitively, to match League.abbrev's
Upper()-based unique constraint). It assumes self.tournament is
already set by a containing visibility mixin; the concrete views
combine it with PublicOrMemberMixin or HostRequiredMixin.
"""

import pytest
from django.http import Http404
from django.test import RequestFactory
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


class _TestView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """Concrete view stack mirroring how real views compose the mixin."""

    template_name = "home.html"  # any existing template; not exercised


def _build(request_factory, tournament, abbrev_kwarg):
    view = _TestView()
    view.request = request_factory.get("/")
    view.request.user = type("Anon", (), {"is_authenticated": False})()
    view.kwargs = {"slug": tournament.slug, "abbrev": abbrev_kwarg}
    view.tournament = tournament
    return view


def test_get_league_resolves_exact_abbrev(rf):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "IR")
    assert view.get_league().pk == league.pk


def test_get_league_resolves_lowercase_abbrev_as_upper(rf):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "ir")
    assert view.get_league().pk == league.pk


def test_get_league_404s_on_unknown_abbrev(rf):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "NOPE")
    with pytest.raises(Http404):
        view.get_league()


def test_get_league_404s_on_cross_tournament_abbrev(rf):
    """A league's abbrev is only unique within its tournament. Resolving
    by abbrev from a different tournament must 404, not leak the league.
    """
    t1 = TournamentFactory(is_public=True)
    t2 = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t2, abbrev="IR")  # exists, but in t2
    view = _build(rf, t1, "IR")
    with pytest.raises(Http404):
        view.get_league()


def test_get_league_caches_result(rf):
    """Repeated calls return the same object without re-querying."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "IR")
    first = view.get_league()
    second = view.get_league()
    assert first is second
```

Note: `rf` is pytest-django's built-in `RequestFactory` fixture — no import needed.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_mixins_league_scoped.py -v`
Expected: `ImportError: cannot import name '_LeagueScopedMixin' from 'core.mixins'`.

- [ ] **Step 3: Add the mixin to `core/mixins.py`**

Open `core/mixins.py`. Just above the existing `class PublicOrMemberMixin(_TournamentScopedMixin):` line, add:

```python
from core.models import League, Tournament  # update existing import
```

(`League` is not currently imported; add it to the existing `from core.models import Tournament` line.)

Then, just before `class _RoleGuardedMixin(_TournamentScopedMixin):`, append:

```python
class _LeagueScopedMixin(_TournamentScopedMixin):
    """Adds ``self.get_league()`` resolving the league from a URL kwarg.

    Must combine with a visibility or role mixin (PublicOrMemberMixin,
    HostRequiredMixin, EditorRequiredMixin) that sets ``self.tournament``
    before callers access ``get_league()``. This mixin deliberately does
    NOT override dispatch — keeping it dispatch-free avoids MRO entanglement
    with the role mixins and makes it safe to drop into any order in the
    bases list.

    The URL kwarg is normalised to uppercase before the lookup so that
    ``/t/foo/leagues/ir/`` and ``/t/foo/leagues/IR/`` both resolve the
    same row (matching ``League.save()`` which uppercases on write).
    """

    #: Override in subclasses if the URL kwarg is named differently.
    league_url_kwarg = "abbrev"

    def get_league(self) -> League:
        if not hasattr(self, "_league_cache"):
            abbrev_raw = self.kwargs.get(self.league_url_kwarg, "")
            self._league_cache = get_object_or_404(
                League,
                tournament=self.tournament,
                abbrev=abbrev_raw.upper(),
            )
        return self._league_cache
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_mixins_league_scoped.py -v`
Expected: 5 passed.

Run the full mixin test suite and the wider core suite:

Run: `uv run pytest core/tests/ -q`
Expected: all tests pass, nothing regresses.

- [ ] **Step 5: Commit**

```bash
git add core/mixins.py core/tests/test_mixins_league_scoped.py
git commit -F - <<'EOF'
feat(core): add _LeagueScopedMixin for league URL resolution (#11)

Previously no mixin resolved a league from a URL kwarg; every view
would have had to repeat the get_object_or_404 dance. This commit
introduces _LeagueScopedMixin as the analogue of the existing
_TournamentScopedMixin and the base for every view in #11 that
operates on a specific league.

The mixin is dispatch-free so it composes cleanly with the role
mixins regardless of bases-list order. URL kwargs are uppercased
before the lookup to honour League.abbrev's Upper()-based unique
constraint, mirroring League.save().

- Add _LeagueScopedMixin subclass of _TournamentScopedMixin
- Add 5 tests covering exact match, case-insensitive lookup,
  unknown abbrev 404, cross-tournament 404, and result caching
EOF
```

---

## Task 3 — League forms (Create + Update)

**Files:**
- Modify: `core/forms.py`
- Create: `core/tests/test_league_forms.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_league_forms.py`:

```python
"""Tests for LeagueCreateForm and LeagueUpdateForm (issue #11)."""

import pytest

from core.forms import LeagueCreateForm, LeagueUpdateForm
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def test_create_form_fields_are_name_and_abbrev():
    form = LeagueCreateForm()
    assert list(form.fields.keys()) == ["name", "abbrev"]


def test_update_form_fields_are_name_and_abbrev():
    form = LeagueUpdateForm(instance=LeagueFactory())
    assert list(form.fields.keys()) == ["name", "abbrev"]


def test_create_form_uppercases_lowercase_abbrev():
    t = TournamentFactory()
    form = LeagueCreateForm(data={"name": "Infrared", "abbrev": "ir"})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "IR"


def test_create_form_rejects_abbrev_with_hyphen():
    t = TournamentFactory()
    form = LeagueCreateForm(data={"name": "X", "abbrev": "E1-SK"})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_create_form_rejects_empty_abbrev():
    form = LeagueCreateForm(data={"name": "X", "abbrev": ""})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_create_form_rejects_empty_name():
    form = LeagueCreateForm(data={"name": "", "abbrev": "IR"})
    assert not form.is_valid()
    assert "name" in form.errors


def test_update_form_lets_caller_rename_abbrev():
    league = LeagueFactory(name="Old", abbrev="OLD")
    form = LeagueUpdateForm(
        instance=league,
        data={"name": "New Name", "abbrev": "NEW"},
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "NEW"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_forms.py -v`
Expected: `ImportError: cannot import name 'LeagueCreateForm' from 'core.forms'`.

- [ ] **Step 3: Add the forms**

Open `core/forms.py`. Update the import block at the top to include `League`:

```python
from core.models import League, Region, Tournament
```

Append at end of file:

```python
class LeagueCreateForm(forms.ModelForm):
    """Create a new league within a tournament.

    The ``tournament`` and ``order`` fields are set by the view, not
    the form — hidden fields would be tamperable via devtools; view-
    level assignment is the authoritative boundary. The model-level
    unique constraints on (tournament, Upper(abbrev)) and
    (tournament, name) surface duplicates as form errors; the narrow
    concurrent-insert race window is caught as IntegrityError by the
    view.
    """

    class Meta:
        model = League
        fields = ["name", "abbrev"]

    def clean_abbrev(self):
        # Uppercase here so the form's cleaned_data matches what
        # League.save() will persist, and so validate_unique sees the
        # same string the DB unique constraint compares.
        abbrev = self.cleaned_data["abbrev"]
        return abbrev.upper() if abbrev else abbrev


class LeagueUpdateForm(LeagueCreateForm):
    """Edit an existing league. Same fields as create."""

    class Meta(LeagueCreateForm.Meta):
        pass
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_forms.py -v`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add core/forms.py core/tests/test_league_forms.py
git commit -F - <<'EOF'
feat(core): add LeagueCreateForm and LeagueUpdateForm (#11)

Previously there were only tournament forms; this commit adds the
two league forms needed by the create and edit views landing in
follow-up tasks.

The abbrev field is uppercased in clean_abbrev so cleaned_data
matches what League.save() will persist, and so validate_unique
sees the canonical form for the Upper()-indexed constraint. The
tournament and order fields are intentionally not on the form —
the view sets them from the URL and max(existing)+1 respectively.

- Add LeagueCreateForm (name + abbrev, upper-coerced)
- Add LeagueUpdateForm subclass reserving future divergence
- Add 7 tests covering field list, case coercion, regex
  rejection, and required-field validation
EOF
```

---

## Task 4 — `LeagueListView` + URL + template

**Files:**
- Create: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/league/list.html`
- Create: `core/tests/test_league_views.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_league_views.py`:

```python
"""Tests for League list / detail / create / update / delete views (#11)."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# LeagueListView
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_list_view_private_tournament_visible_to_member(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(user)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200


def test_list_view_hides_chrome_for_read_only_user(client):
    """Non-host readers should not see the 'New league' or Edit/Delete
    buttons. Exact-string check is fragile; use a sentinel."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" not in response.content


def test_list_view_shows_chrome_for_host(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" in response.content


def test_list_view_orders_leagues_by_order_field(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="Z", name="Zed", order=3)
    LeagueFactory(tournament=t, abbrev="A", name="Alpha", order=1)
    LeagueFactory(tournament=t, abbrev="M", name="Mid", order=2)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    body = response.content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: `django.urls.exceptions.NoReverseMatch: Reverse for 'league_list' not found.`

- [ ] **Step 3: Create `core/league_views.py` with `LeagueListView`**

Create `core/league_views.py`:

```python
"""HTML class-based views for League + Stage CRUD (issue #11).

Mirrors the structure of ``core.tournament_views``: mutating views
use ``HostRequiredMixin``, read views use ``PublicOrMemberMixin``.
Each league-specific view composes ``_LeagueScopedMixin`` to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from django.views.generic import ListView

from core.mixins import PublicOrMemberMixin
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class LeagueListView(PublicOrMemberMixin, ListView):
    """Reorderable list of leagues in a tournament.

    Read-gated: visible to anyone who can see the tournament (public +
    members). Drag-drop reorder chrome and create/edit/delete buttons
    are template-gated on ``can_edit``.
    """

    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
```

- [ ] **Step 4: Wire the URL in `core/tournament_urls.py`**

Open `core/tournament_urls.py`. Update the imports:

```python
from django.urls import path

from core import league_views, tournament_views
```

Append to `urlpatterns` (keep the existing three patterns first):

```python
    path(
        "leagues/",
        league_views.LeagueListView.as_view(),
        name="league_list",
    ),
```

- [ ] **Step 5: Create the template**

Create `templates/league/list.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:league_create' slug=tournament.slug %}">New league</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<h2 class="h4 mb-3">Leagues</h2>

{% if leagues %}
  <ul class="list-group" id="league-list"
      {% if can_edit %}data-reorder-url="{% url 'tournament:league_reorder' slug=tournament.slug %}"{% endif %}>
    {% for league in leagues %}
      <li class="list-group-item d-flex justify-content-between align-items-center"
          data-pk="{{ league.pk }}">
        <span>
          {% if can_edit %}<i class="bi bi-grip-vertical text-muted me-2"></i>{% endif %}
          <strong>{{ league.abbrev }}</strong> —
          <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.name }}</a>
        </span>
        {% if can_edit %}
          <span class="btn-group btn-group-sm">
            <a class="btn btn-outline-secondary"
               href="{% url 'tournament:league_edit' slug=tournament.slug abbrev=league.abbrev %}">Edit</a>
            <a class="btn btn-outline-danger"
               href="{% url 'tournament:league_delete' slug=tournament.slug abbrev=league.abbrev %}">Delete</a>
          </span>
        {% endif %}
      </li>
    {% endfor %}
  </ul>
{% else %}
  <p class="text-muted">No leagues yet.</p>
{% endif %}
{% endblock %}
```

Note: the `{% url %}` tags reference URL names that don't exist yet (`league_create`, `league_detail`, `league_edit`, `league_delete`, `league_reorder`). Tests at this stage will fail on template rendering unless we either (a) wrap each `{% url %}` in `{% if can_edit %}` — which we partially do — or (b) add all URL patterns as stubs now.

The cleanest path: add all ten URL patterns to `tournament_urls.py` as part of this task, pointing at placeholder views that `raise NotImplementedError`. Subsequent tasks flesh out each view. This keeps the template compilable at every step.

- [ ] **Step 5b: Add URL stubs for all ten patterns**

Append all remaining patterns to `core/tournament_urls.py`. Before the existing edit/delete/dashboard block, insert a forward declaration importing a placeholder class:

Actually simpler — add each URL pointing to `league_views` modules, and create stub CBVs. In `core/league_views.py`, after `LeagueListView`, add:

```python
from django.views import View
from django.http import HttpResponse


class _Stub(View):
    """Placeholder while the rest of #11's views are filled in task-by-task."""

    def get(self, request, *args, **kwargs):
        return HttpResponse("stub", status=501)

    post = get
```

And in `core/tournament_urls.py`, append (after `league_list`):

```python
    path(
        "leagues/new/",
        league_views._Stub.as_view(),
        name="league_create",
    ),
    path(
        "leagues/reorder/",
        league_views._Stub.as_view(),
        name="league_reorder",
    ),
    path(
        "leagues/<str:abbrev>/",
        league_views._Stub.as_view(),
        name="league_detail",
    ),
    path(
        "leagues/<str:abbrev>/edit/",
        league_views._Stub.as_view(),
        name="league_edit",
    ),
    path(
        "leagues/<str:abbrev>/delete/",
        league_views._Stub.as_view(),
        name="league_delete",
    ),
    path(
        "leagues/<str:abbrev>/stages/new/",
        league_views._Stub.as_view(),
        name="stage_create",
    ),
    path(
        "leagues/<str:abbrev>/stages/reorder/",
        league_views._Stub.as_view(),
        name="stage_reorder",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/edit/",
        league_views._Stub.as_view(),
        name="stage_edit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/delete/",
        league_views._Stub.as_view(),
        name="stage_delete",
    ),
```

Each subsequent task replaces the `_Stub` reference with the real view class. `_Stub` is deleted from `core/league_views.py` in the nav-wiring task (Task 15) once all views exist.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: 6 passed.

Run the full suite to confirm no URL-resolution regressions:

Run: `uv run pytest -q`
Expected: everything passes.

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/league/list.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): add LeagueListView with reorderable list template (#11)

Previously there was no HTML entry point for listing leagues; the
tournament dashboard showed a flat read-only list. This commit
adds /t/<slug>/leagues/ as a PublicOrMember-gated list view that
matches AC #1's reorder-and-manage framing.

The template is drag-drop-ready: each <li> carries data-pk and
the <ul> carries data-reorder-url when the caller can edit. The
actual Sortable.js wire-up and reorder endpoint land in a later
task; this commit only introduces the list render and URL stubs
for the other nine #11 routes so templates referencing them
compile cleanly task-by-task.

- Add core/league_views.py with LeagueListView + _Stub placeholder
- Append ten URL patterns to core/tournament_urls.py (one real,
  nine pointing at _Stub)
- Add templates/league/list.html with Bootstrap list group,
  per-row drag handle, Edit/Delete buttons gated on can_edit
- Add 6 view tests covering anon/member/host visibility and
  ordering
EOF
```

---

## Task 5 — `LeagueCreateView` + shared form template

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/league/form.html`
- Modify: `core/tests/test_league_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_league_views.py`:

```python
# ---------------------------------------------------------------------------
# LeagueCreateView
# ---------------------------------------------------------------------------


def test_create_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def test_create_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_create_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 403


def test_create_view_host_creates_and_redirects(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Infrared", "abbrev": "ir"})
    assert response.status_code == 302
    detail_url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    assert response["Location"] == detail_url
    assert t.leagues.count() == 1
    league = t.leagues.get()
    assert league.name == "Infrared"
    assert league.abbrev == "IR"
    assert league.order == 1


def test_create_view_auto_appends_order(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    LeagueFactory(tournament=t, order=1)
    LeagueFactory(tournament=t, order=2)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Third", "abbrev": "THIRD"})
    assert response.status_code == 302
    assert t.leagues.get(abbrev="THIRD").order == 3


def test_create_view_duplicate_abbrev_rerenders_with_error(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Infrared v2", "abbrev": "IR"})
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: existing list tests still pass; the six new ones fail with 501 (the `_Stub` responds 501).

- [ ] **Step 3: Add `LeagueCreateView` to `core/league_views.py`**

Update imports at the top of `core/league_views.py`:

```python
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView

from core.forms import LeagueCreateForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items
```

Append after `LeagueListView`:

```python
class LeagueCreateView(HostRequiredMixin, CreateView):
    """Create a new league. Host-only (site/region admins pass via HostRequiredMixin).

    The ``tournament`` FK and ``order`` field are set in form_valid:
    tournament from the URL, order auto-appended as max(existing)+1.
    Race handling mirrors TournamentCreateView — concurrent inserts
    that both pass validate_unique but collide at the DB layer surface
    as a form-level error rather than a 500.
    """

    form_class = LeagueCreateForm
    template_name = "league/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = "New league"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.tournament = self.tournament
        current_max = self.tournament.leagues.aggregate(m=Max("order"))["m"] or 0
        form.instance.order = current_max + 1
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. "
                "Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=self.object.abbrev,
        )
```

- [ ] **Step 4: Swap the `_Stub` for `LeagueCreateView` in `tournament_urls.py`**

Edit `core/tournament_urls.py`:

```python
    path(
        "leagues/new/",
        league_views.LeagueCreateView.as_view(),
        name="league_create",
    ),
```

- [ ] **Step 5: Create the shared form template**

Create `templates/league/form.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ form_title }}</h2>
<form method="post" novalidate>
  {% csrf_token %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">{{ submit_label }}</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:league_list' slug=tournament.slug %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: all league-view tests pass (originals + 6 new).

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/league/form.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): add LeagueCreateView with auto-appended order (#11)

Previously the league_create URL pointed at a _Stub; this commit
fills it in. New leagues inherit tournament from the URL and get
order = max(existing)+1 automatically — the host reorders via
drag-drop afterwards (that endpoint lands in a later task).

Race handling mirrors TournamentCreateView: concurrent inserts
that both pass validate_unique but collide on the (tournament,
Upper(abbrev)) or (tournament, name) unique constraints surface
as a form-level error on the abbrev field rather than a 500.

- Add LeagueCreateView in core/league_views.py
- Wire /t/<slug>/leagues/new/ to the real view
- Add templates/league/form.html as the shared create/edit form
- Add 6 view tests covering auth, permission, happy path,
  auto-append order, and duplicate-abbrev race
EOF
```

---

## Task 6 — `LeagueDetailView` + template

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/league/detail.html`
- Modify: `core/tests/test_league_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_league_views.py`:

```python
# ---------------------------------------------------------------------------
# LeagueDetailView
# ---------------------------------------------------------------------------


def test_detail_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_unknown_abbrev_404s(client):
    t = TournamentFactory(is_public=True)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "NOPE"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_lowercase_abbrev_resolves_same_league(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "ir"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_shows_stages_in_order(client):
    from core.tests.factories import StageFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, name="Finals", order=2)
    StageFactory(league=league, name="Groups", order=1)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert body.index("Groups") < body.index("Finals")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: five new tests fail (stub returns 501, doesn't render HTML).

- [ ] **Step 3: Add `LeagueDetailView` to `core/league_views.py`**

Update imports to include `TemplateView` and `_LeagueScopedMixin`:

```python
from django.views.generic import ListView, TemplateView
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
```

Append after `LeagueCreateView`:

```python
class LeagueDetailView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """League detail = metadata + reorderable stages list.

    Read-gated like LeagueListView. Host-only chrome (edit/delete
    buttons, drag handles, new-stage button) is template-gated on
    ``can_edit``.
    """

    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stages"] = self.get_league().stages.order_by("order")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
```

- [ ] **Step 4: Swap the `_Stub` for `LeagueDetailView` in `tournament_urls.py`**

```python
    path(
        "leagues/<str:abbrev>/",
        league_views.LeagueDetailView.as_view(),
        name="league_detail",
    ),
```

- [ ] **Step 5: Create the template**

Create `templates/league/detail.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-outline-primary btn-sm me-2"
       href="{% url 'tournament:league_edit' slug=tournament.slug abbrev=league.abbrev %}">Edit</a>
    <a class="btn btn-outline-danger btn-sm me-2"
       href="{% url 'tournament:league_delete' slug=tournament.slug abbrev=league.abbrev %}">Delete</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ league.abbrev }} — {{ league.name }}</h2>

<dl class="row">
  <dt class="col-sm-3">Abbrev</dt>
  <dd class="col-sm-9"><code>{{ league.abbrev }}</code></dd>
  <dt class="col-sm-3">Order</dt>
  <dd class="col-sm-9">{{ league.order }}</dd>
</dl>

<div class="d-flex justify-content-between align-items-center mt-4 mb-2">
  <h3 class="h5 mb-0">Stages</h3>
  {% if can_edit %}
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:stage_create' slug=tournament.slug abbrev=league.abbrev %}">New stage</a>
  {% endif %}
</div>

{% if stages %}
  <ul class="list-group" id="stage-list"
      {% if can_edit %}data-reorder-url="{% url 'tournament:stage_reorder' slug=tournament.slug abbrev=league.abbrev %}"{% endif %}>
    {% for stage in stages %}
      <li class="list-group-item d-flex justify-content-between align-items-center"
          data-pk="{{ stage.pk }}">
        <span>
          {% if can_edit %}<i class="bi bi-grip-vertical text-muted me-2"></i>{% endif %}
          {{ stage.name }}
          <span class="badge bg-secondary ms-2">{{ stage.get_stage_type_display|default:stage.stage_type }}</span>
          <span class="badge bg-light text-dark border ms-1">{{ stage.get_status_display }}</span>
        </span>
        {% if can_edit %}
          <span class="btn-group btn-group-sm">
            <a class="btn btn-outline-secondary"
               href="{% url 'tournament:stage_edit' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Edit</a>
            <a class="btn btn-outline-danger"
               href="{% url 'tournament:stage_delete' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Delete</a>
          </span>
        {% endif %}
      </li>
    {% endfor %}
  </ul>
{% else %}
  <p class="text-muted">No stages yet.</p>
{% endif %}
{% endblock %}
```

Note: `Stage.get_stage_type_display` does not exist today because `stage_type` is a free-text CharField on the model (no choices at the model layer). The template uses `|default:stage.stage_type` to fall back to the raw value. When #15 or #38 refactors `stage_type` to a TextChoices enum on the model, this fallback naturally stops firing.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: all tests pass (originals + new five).

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/league/detail.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): add LeagueDetailView with stages list (#11)

Previously league_detail pointed at a _Stub; this commit fills it
in as the "league detail = stages list" page decided in the spec
(no separate /stages/ route; detail IS the list). The template
renders drag-drop-ready stage rows with data-pk, status + type
badges, and host-gated chrome for new/edit/delete.

The get_stage_type_display fallback handles the v1 reality that
core.Stage.stage_type is a free-text CharField; when #38 or #15
enforces choices at the model layer the fallback stops firing.

- Add LeagueDetailView composing _LeagueScopedMixin
- Wire /t/<slug>/leagues/<abbrev>/ to the real view
- Add templates/league/detail.html with league metadata and
  reorderable stages list
- Add 5 view tests covering anon/member/unknown-abbrev/case-
  insensitive lookup and stage ordering
EOF
```

---

## Task 7 — `LeagueUpdateView`

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Modify: `core/tests/test_league_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_league_views.py`:

```python
# ---------------------------------------------------------------------------
# LeagueUpdateView
# ---------------------------------------------------------------------------


def test_update_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_update_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_update_view_host_renames_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"name": "Infrared (renamed)", "abbrev": "IRR"})
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.name == "Infrared (renamed)"
    assert league.abbrev == "IRR"


def test_update_view_rejects_duplicate_abbrev(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    LeagueFactory(tournament=t, abbrev="VIS")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"name": "Renamed", "abbrev": "VIS"})
    assert response.status_code == 200  # re-render
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: four new tests fail.

- [ ] **Step 3: Add `LeagueUpdateView`**

Update imports in `core/league_views.py`:

```python
from django.views.generic.edit import CreateView, UpdateView
from core.forms import LeagueCreateForm, LeagueUpdateForm
```

Append after `LeagueDetailView`:

```python
class LeagueUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a league. Host-only. Uses _LeagueScopedMixin to resolve the
    target row; UpdateView's get_object is overridden to defer to
    self.get_league() so a single code path resolves the league.
    """

    form_class = LeagueUpdateForm
    template_name = "league/form.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit {self.object.abbrev}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": self.tournament.slug, "abbrev": self.object.abbrev},
        )

    def form_valid(self, form):
        # Mirror of LeagueCreateView race handling: validate_unique catches
        # the common case, but concurrent renames can race at the DB layer.
        try:
            return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. "
                "Try a different value.",
            )
            return self.form_invalid(form)
```

- [ ] **Step 4: Swap the `_Stub`**

In `core/tournament_urls.py`:

```python
    path(
        "leagues/<str:abbrev>/edit/",
        league_views.LeagueUpdateView.as_view(),
        name="league_edit",
    ),
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add core/league_views.py core/tournament_urls.py core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): add LeagueUpdateView (#11)

Previously league_edit pointed at a _Stub; this commit fills it
in. The view reuses the shared form.html template from the create
flow and inherits race-catching from the same concurrent-rename
pattern used in TournamentUpdateView (#10) and LeagueCreateView.

get_object is overridden to defer to _LeagueScopedMixin.get_league
so the case-insensitive abbrev lookup logic lives in exactly one
place — UpdateView's own slug_field/slug_url_kwarg plumbing would
miss the uppercase normalisation and split the resolution path.

- Add LeagueUpdateView in core/league_views.py
- Wire /t/<slug>/leagues/<abbrev>/edit/ to the real view
- Add 4 view tests covering auth, permission, happy-path rename,
  and duplicate-abbrev re-render
EOF
```

---

## Task 8 — `LeagueDeleteView` with typed-abbrev confirmation + teams pre-check

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/league/delete.html`
- Modify: `core/tests/test_league_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_league_views.py`:

```python
# ---------------------------------------------------------------------------
# LeagueDeleteView
# ---------------------------------------------------------------------------


def test_delete_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_delete_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_delete_view_host_gets_confirmation_page(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"confirm_abbrev" in response.content


def test_delete_view_empty_league_deletes_on_matching_confirm(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_list", kwargs={"slug": t.slug},
    )
    assert t.leagues.count() == 0


def test_delete_view_mismatched_confirm_rerenders(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "WRONG"})
    assert response.status_code == 200
    assert t.leagues.count() == 1


def test_delete_view_league_with_teams_is_refused_even_on_matching_confirm(client):
    from core.tests.factories import TeamFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league)  # one team, no StageEntry
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 1
    # Error message references teams.
    assert b"team" in response.content.lower()


def test_delete_view_rejects_http_delete_method(client):
    """DELETE /t/<slug>/leagues/<abbrev>/delete/ must not bypass the
    typed-abbrev confirmation. http_method_names strips 'delete'."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.delete(url)
    assert response.status_code == 405
    assert t.leagues.count() == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: seven new tests fail.

- [ ] **Step 3: Add `LeagueDeleteView`**

Update imports in `core/league_views.py`:

```python
from django.db.models import Max, ProtectedError
from django.views.generic.edit import CreateView, DeleteView, UpdateView
```

Append after `LeagueUpdateView`:

```python
class LeagueDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a league. Host-only. Typed-abbrev confirmation.

    Three safeguards on top of the baseline DeleteView:

    1. HTTP DELETE is stripped from http_method_names for the same
       reason TournamentDeleteView does so: Django's DeletionMixin
       wires .delete() to dispatch independently of .post(), so an
       authenticated host with a CSRF token could bypass the typed
       confirmation. We only want browser GET+POST.

    2. The AC #5 pre-check refuses delete if any Team still references
       the league. The DB PROTECT on StageEntry.team only catches
       teams that are in a stage entry; AC wording is broader ("with
       existing teams/matches"), so the view adds this pre-check.

    3. ProtectedError from the super().form_valid() cascade is caught
       and converted to a re-render. Today this handles the race
       window between the teams.exists() pre-check and the actual
       delete; future tickets (e.g. #20 making Match.stage PROTECT)
       will activate the catch further down the cascade without
       further view changes.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "league/delete.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.object
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx.setdefault("confirm_error", None)
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        confirm = request.POST.get("confirm_abbrev", "").strip().upper()
        if confirm != self.object.abbrev:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                f"Type the league abbrev '{self.object.abbrev}' "
                "exactly to confirm."
            )
            return self.render_to_response(ctx)
        if self.object.teams.exists():
            ctx = self.get_context_data(object=self.object)
            team_count = self.object.teams.count()
            ctx["confirm_error"] = (
                f"This league has {team_count} team(s). Remove "
                "teams first, or withdraw them, before deleting the "
                "league."
            )
            return self.render_to_response(ctx)
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                "This league cannot be deleted because one or more of "
                "its stages has frozen entries or references that "
                "prevent removal. Resolve those first."
            )
            return self.render_to_response(ctx)

    def get_success_url(self):
        return reverse(
            "tournament:league_list", kwargs={"slug": self.tournament.slug},
        )
```

- [ ] **Step 4: Swap the `_Stub`**

```python
    path(
        "leagues/<str:abbrev>/delete/",
        league_views.LeagueDeleteView.as_view(),
        name="league_delete",
    ),
```

- [ ] **Step 5: Create the template**

Create `templates/league/delete.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Delete league: {{ league.abbrev }} — {{ league.name }}</h2>

<div class="alert alert-warning">
  <strong>This action cannot be undone.</strong>
  Deleting this league will also remove:
  <ul class="mb-0">
    <li>{{ league.stages.count }} stage(s)</li>
    <li>Any teams registered to this league (currently: {{ league.teams.count }})</li>
  </ul>
</div>

{% if confirm_error %}
  <div class="alert alert-danger" role="alert">{{ confirm_error }}</div>
{% endif %}

<form method="post" novalidate>
  {% csrf_token %}
  <label class="form-label" for="confirm_abbrev">
    Type the league abbrev <code>{{ league.abbrev }}</code> to confirm:
  </label>
  <input type="text" id="confirm_abbrev" name="confirm_abbrev"
         class="form-control mb-3"
         {% if confirm_error %}aria-invalid="true"{% endif %}
         autocomplete="off" required>
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-danger">Delete league</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/league/delete.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): add LeagueDeleteView with typed-abbrev confirm (#11)

Previously league_delete pointed at a _Stub; this commit fills it
in with three layered safeguards: HTTP DELETE stripped from
http_method_names, a form-layer teams.exists() pre-check matching
AC #5's "existing teams" wording (broader than the DB-level
StageEntry.team PROTECT), and a ProtectedError catch for the race
window and future PROTECT additions.

The template reuses the #10 typed-confirmation shape (aria-invalid
on mismatch, inline error banner) so hosts see consistent
destructive-action UX across tournament and league deletes.

- Add LeagueDeleteView with typed-abbrev POST flow
- Wire /t/<slug>/leagues/<abbrev>/delete/
- Add templates/league/delete.html mirroring the tournament
  delete page
- Add 7 view tests covering auth, permission, confirmation page,
  happy-path delete, mismatched-confirm re-render, league-with-
  teams refusal, and HTTP DELETE rejection
EOF
```

---

## Task 9 — `LeagueReorderView` + Sortable.js in base.html + inline JS in list.html

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Modify: `templates/base.html`
- Modify: `templates/league/list.html` (append inline `<script>`)
- Create: `core/tests/test_reorder.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_reorder.py`:

```python
"""Tests for League + Stage reorder endpoints (issue #11).

Endpoints accept JSON body {"ordered_ids": [int, ...]} and respond
204 on success or 400 with a documented error shape on validation
failure. Reindex is done inside transaction.atomic() using a
two-pass pk-offset-sentinel / final-rank algorithm compatible with
both SQLite and PostgreSQL (no deferrable unique constraints).
"""

import json
from unittest.mock import patch

import pytest
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _host_client(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    return client


# ---------------------------------------------------------------------------
# LeagueReorderView — auth
# ---------------------------------------------------------------------------


def test_league_reorder_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url, data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 302


def test_league_reorder_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url, data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# LeagueReorderView — happy paths
# ---------------------------------------------------------------------------


def test_league_reorder_full_reverse(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l3.pk, l2.pk, l1.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    l1.refresh_from_db()
    l2.refresh_from_db()
    l3.refresh_from_db()
    assert l3.order == 1
    assert l2.order == 2
    assert l1.order == 3


def test_league_reorder_noop_idempotent(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, l2.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    l1.refresh_from_db()
    l2.refresh_from_db()
    assert l1.order == 1
    assert l2.order == 2


# ---------------------------------------------------------------------------
# LeagueReorderView — validation
# ---------------------------------------------------------------------------


def test_league_reorder_rejects_invalid_json(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(url, data="not json", content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_json"


def test_league_reorder_rejects_missing_ordered_ids_key(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url, data=json.dumps({"foo": "bar"}), content_type="application/json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "malformed_body"


def test_league_reorder_rejects_non_int_list_elements(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": ["a", "b"]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "malformed_body"


def test_league_reorder_rejects_missing_ids(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, l2.pk]}),  # l3 missing
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert l3.pk in body["detail"]["missing"]


def test_league_reorder_rejects_extra_ids_from_other_tournament(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    other_league = LeagueFactory()  # different tournament
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, other_league.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert other_league.pk in body["detail"]["extra"]


# ---------------------------------------------------------------------------
# LeagueReorderView — atomicity
# ---------------------------------------------------------------------------


def test_league_reorder_atomicity_rolls_back_on_pass2_failure(client):
    """If pass 2 fails mid-reindex, pass 1's sentinel changes must
    roll back. Verified by patching the internal helper to apply
    pass 1 then raise, and asserting orders are unchanged."""
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})

    original_orders = {l.pk: l.order for l in [l1, l2, l3]}

    def raise_after_pass_1(queryset, ordered_ids):
        for pk in ordered_ids:
            queryset.filter(pk=pk).update(order=pk + 1_000_000)
        raise RuntimeError("simulated pass-2 failure")

    with patch(
        "core.league_views._reindex_order_inner",
        side_effect=raise_after_pass_1,
    ):
        with pytest.raises(RuntimeError):
            client.post(
                url,
                data=json.dumps({"ordered_ids": [l3.pk, l2.pk, l1.pk]}),
                content_type="application/json",
            )

    for league in [l1, l2, l3]:
        league.refresh_from_db()
        assert league.order == original_orders[league.pk]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_reorder.py -v`
Expected: tests fail at the `_Stub` response (501 not 204 / 400).

- [ ] **Step 3: Add the reindex helper and `LeagueReorderView`**

Update imports in `core/league_views.py`:

```python
import json
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
```

(`IntegrityError`, `transaction`, and `HttpResponse` may already be imported from earlier tasks; Django's CSRF middleware protects POST endpoints by default, so no `csrf_protect` decorator is needed.)

After the imports and `_Stub` class, add the helper:

```python
def _reindex_order_inner(queryset, ordered_ids):
    """Two-pass reindex assuming ordered_ids is validated to match the
    queryset's pk set exactly. Pass 1 offsets each row's order by
    pk + 1_000_000 (guaranteed unique above any plausible existing
    order). Pass 2 assigns final ranks 1..N in submitted sequence.
    Must run inside transaction.atomic() — the caller's responsibility.
    """
    for pk in ordered_ids:
        queryset.filter(pk=pk).update(order=pk + 1_000_000)
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=rank)
```

Append after `LeagueDeleteView`:

```python
class LeagueReorderView(HostRequiredMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder leagues.

    Response: 204 on success; 400 with {"error": "...", "detail": ...}
    on validation failure. All reindex work runs inside a single
    transaction.atomic() so a partial failure (see
    test_league_reorder_atomicity_rolls_back_on_pass2_failure) leaves
    every row's order at its pre-POST value.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if (
            not isinstance(ordered_ids, list)
            or not all(isinstance(x, int) for x in ordered_ids)
        ):
            return JsonResponse({"error": "malformed_body"}, status=400)

        queryset = self.tournament.leagues.all()
        current_ids = set(queryset.values_list("pk", flat=True))
        submitted_ids = set(ordered_ids)

        missing = sorted(current_ids - submitted_ids)
        extra = sorted(submitted_ids - current_ids)
        if missing or extra:
            return JsonResponse(
                {
                    "error": "id_set_mismatch",
                    "detail": {"missing": missing, "extra": extra},
                },
                status=400,
            )

        with transaction.atomic():
            _reindex_order_inner(queryset, ordered_ids)

        return HttpResponse(status=204)
```

- [ ] **Step 4: Swap the `_Stub` and load Sortable.js**

In `core/tournament_urls.py`:

```python
    path(
        "leagues/reorder/",
        league_views.LeagueReorderView.as_view(),
        name="league_reorder",
    ),
```

Open `templates/base.html`. Inside the `<head>` (after the existing `<meta>` tags and before the Bootstrap `<link>`), add the CSRF meta tag:

```html
    <meta name="csrf-token" content="{{ csrf_token }}">
```

Rendering `{{ csrf_token }}` forces Django to generate the token on any page, so the JS has a reliable source regardless of whether the page contains a form.

Find the Bootstrap bundle `<script>` line near the end:

```html
    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"
```

Just before the closing `</body>` (after the bootstrap script), append:

```html
    <script src="https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js"
            integrity="sha384-{{ sri-hash-from-step-5b }}"
            crossorigin="anonymous"
            defer></script>
    <script src="{% static 'js/reorder.js' %}" defer></script>
```

Replace `{{ sri-hash-from-step-5b }}` with the real hash computed in Step 5b.

- [ ] **Step 5: Create the reorder JavaScript**

Create `static/js/reorder.js`:

```javascript
// Shared reorder handler (issue #11).
//
// Any <ul>/<ol>/<tbody> with id="league-list" or id="stage-list"
// (or any element with data-reorder-url set) gets a Sortable
// instance whose onEnd handler POSTs {"ordered_ids": [...]} to
// the URL in data-reorder-url, using the csrftoken cookie as
// X-CSRFToken. On 204 we do nothing (the DOM already reflects
// the new order). On 4xx we reload the page to re-sync.

(function () {
  function getCSRFToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function wireReorder(el) {
    const url = el.dataset.reorderUrl;
    if (!url || typeof Sortable === "undefined") {
      return;
    }
    Sortable.create(el, {
      animation: 150,
      handle: ".bi-grip-vertical",
      onEnd: async function () {
        const orderedIds = Array.from(el.querySelectorAll("[data-pk]")).map(
          (row) => parseInt(row.dataset.pk, 10),
        );
        const response = await fetch(url, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": getCSRFToken(),
          },
          body: JSON.stringify({ ordered_ids: orderedIds }),
        });
        if (!response.ok) {
          window.location.reload();
        }
      },
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document
      .querySelectorAll("[data-reorder-url]")
      .forEach(wireReorder);
  });
})();
```

Note: `static/` already exists (with a `.gitkeep`), `STATICFILES_DIRS = [BASE_DIR / "static"]` is already configured in `rcj_scoreboard/settings.py:126`, and `templates/base.html:1` already has `{% load static %}`. The only new file is `static/js/reorder.js` itself.

Verify the staticfiles finder picks it up:

Run: `uv run python manage.py findstatic js/reorder.js`
Expected: the absolute path of the new file is printed.

### Step 5b: Compute and pin the Sortable.js SRI hash

Run these two commands to fetch and hash the pinned version (sortablejs 1.15.2):

```bash
curl -sL https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js \
  | openssl dgst -sha384 -binary \
  | openssl base64 -A
```

Copy the printed base64 hash into the `integrity="sha384-..."` attribute in `templates/base.html` added in Step 4, replacing `{{ sri-hash-from-step-5b }}`.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_reorder.py -v`
Expected: all tests pass (the JS is not exercised by Django tests; only the JSON endpoint is).

Run the full suite:

Run: `uv run pytest -q`
Expected: everything passes.

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/base.html static/js/reorder.js core/tests/test_reorder.py
git commit -F - <<'EOF'
feat(core): add LeagueReorderView + Sortable.js wiring (#11)

Previously reorder was a stub; this commit fills it in with a
JSON POST endpoint, a two-pass transaction-atomic reindex
algorithm, and a Sortable.js client-side wire-up loaded from
jsDelivr. The algorithm is portable across SQLite and PostgreSQL
(no deferrable unique constraints); pass 1 offsets orders by
pk + 1_000_000 (guaranteed above any plausible existing order),
pass 2 assigns 1..N ranks.

The endpoint's JSON validation is documented: invalid_json for
bad body, malformed_body for missing/non-int ordered_ids,
id_set_mismatch with detail.missing/extra for drift between the
submitted set and the tournament's current set. A partial failure
during reindex (mocked in the atomicity test) rolls back via
transaction.atomic() — the test patches the internal helper to
apply pass 1 and then raise, proving pass-1 changes are reverted.

- Add _reindex_order_inner helper and LeagueReorderView
- Wire /t/<slug>/leagues/reorder/ to the real view
- Load Sortable.js and static/js/reorder.js from base.html
- Add static/js/reorder.js shared handler (any element with
  data-reorder-url becomes a Sortable target)
- Add 10 endpoint tests covering auth, permission, happy path,
  validation failures, and rollback atomicity
EOF
```

---

## Task 10 — Stage forms (Create + Update)

**Files:**
- Modify: `core/forms.py`
- Create: `core/tests/test_stage_forms.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_stage_forms.py`:

```python
"""Tests for StageCreateForm and StageUpdateForm (issue #11)."""

import pytest

from core.forms import StageCreateForm, StageUpdateForm
from core.tests.factories import StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)

pytestmark = pytest.mark.django_db


def test_create_form_fields_are_name_and_stage_type():
    form = StageCreateForm()
    assert list(form.fields.keys()) == ["name", "stage_type"]


def test_create_form_does_not_expose_league_app():
    """league_app is v1-hardcoded to 'soccer' in the view, not the form."""
    form = StageCreateForm()
    assert "league_app" not in form.fields


def test_create_form_does_not_expose_order():
    form = StageCreateForm()
    assert "order" not in form.fields


def test_create_form_does_not_expose_status():
    """status is transition-driven (#20, #27, #28), not host-editable."""
    form = StageCreateForm()
    assert "status" not in form.fields


def test_create_form_stage_type_choices_are_three_soccer_values():
    form = StageCreateForm()
    choice_values = [c[0] for c in form.fields["stage_type"].choices]
    # ChoiceField prepends a blank choice only if `required=False`; we
    # keep required=True, so all three soccer values are present and
    # there is no blank entry.
    assert set(choice_values) == {
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SWISS,
        STAGE_TYPE_SINGLE_ELIM,
    }


def test_create_form_rejects_unknown_stage_type():
    form = StageCreateForm(data={"name": "X", "stage_type": "drivetrain"})
    assert not form.is_valid()
    assert "stage_type" in form.errors


def test_create_form_accepts_each_soccer_type():
    for stype in [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM]:
        form = StageCreateForm(data={"name": "X", "stage_type": stype})
        assert form.is_valid(), (stype, form.errors)


def test_update_form_fields_match_create():
    form = StageUpdateForm(instance=StageFactory())
    assert list(form.fields.keys()) == ["name", "stage_type"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_stage_forms.py -v`
Expected: `ImportError: cannot import name 'StageCreateForm' from 'core.forms'`.

- [ ] **Step 3: Add the forms**

Open `core/forms.py`. Update the imports:

```python
from core.models import League, Region, Stage, Tournament
from core.scopes import can_create_tournament_in_region

# v1 exception — first and only core -> soccer import in the codebase.
# Bounded to this module. The day a second league app lands (e.g. rescue
# or quiz), #38's registry pattern replaces this import with a pluggable
# lookup; until then duplicating the three constants into a core-owned
# list would be busywork with a drift-detection test as its only value.
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
```

Append at end of file:

```python
_STAGE_TYPE_CHOICES = [
    (STAGE_TYPE_ROUND_ROBIN, "Round-robin"),
    (STAGE_TYPE_SWISS, "Swiss"),
    (STAGE_TYPE_SINGLE_ELIM, "Single elimination"),
]


class StageCreateForm(forms.ModelForm):
    """Create a new stage within a league.

    ``league`` is set by the view (from the URL's <abbrev>).
    ``league_app`` is set by the view to the hardcoded string
    ``"soccer"`` — v1 supports exactly one league app; #38's
    registry widens this. ``order`` is set by the view to
    max(existing)+1. ``status`` stays at the model default
    (``draft``); transitions are driven by later features
    (#20 fixture generation, #27/#28 result entry) and are not
    exposed to the host in v1.
    """

    stage_type = forms.ChoiceField(choices=_STAGE_TYPE_CHOICES)

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]


class StageUpdateForm(StageCreateForm):
    """Edit an existing stage. Same field set as create; the separate
    class reserves a hook for future divergence (e.g. freezing
    stage_type after fixtures are generated)."""

    class Meta(StageCreateForm.Meta):
        pass
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_stage_forms.py -v`
Expected: 8 passed.

- [ ] **Step 5: Commit**

```bash
git add core/forms.py core/tests/test_stage_forms.py
git commit -F - <<'EOF'
feat(core): add StageCreateForm and StageUpdateForm (#11)

Previously no form surfaced stage_type to hosts; this commit adds
the two forms and makes the deliberate v1 exception of importing
stage-type constants from soccer.models into core.forms (first
core -> soccer import in the codebase, bounded to this file with
a comment explaining the #38 registry path that will invert it).

league_app, order, and status are intentionally NOT on the form:
the view sets league_app="soccer" and order=max+1; status stays
at the model default until #20/#27/#28 flip it as a side-effect
of real lifecycle events.

- Add _STAGE_TYPE_CHOICES tuple with human-readable labels
- Add StageCreateForm exposing only name + stage_type
- Add StageUpdateForm subclass reserving future divergence
- Add 8 tests asserting the field list, choice coverage,
  unknown-value rejection, and parity between create/update
EOF
```

---

## Task 11 — `StageCreateView`

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/stage/form.html`
- Create: `core/tests/test_stage_views.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_stage_views.py`:

```python
"""Tests for Stage create / update / delete views (issue #11)."""

import pytest
from django.urls import reverse

from core.models import Stage, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS

pytestmark = pytest.mark.django_db


def _host_on(tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST,
    )
    return host


# ---------------------------------------------------------------------------
# StageCreateView
# ---------------------------------------------------------------------------


def test_stage_create_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_create_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_stage_create_host_creates_with_defaults(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    stage = Stage.objects.get(league=league)
    assert stage.name == "Groups"
    assert stage.stage_type == STAGE_TYPE_ROUND_ROBIN
    assert stage.league_app == "soccer"
    assert stage.status == Stage.Status.DRAFT
    assert stage.order == 1


def test_stage_create_auto_appends_order(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, order=1)
    StageFactory(league=league, order=2)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    client.post(
        url, {"name": "Finals", "stage_type": STAGE_TYPE_SWISS},
    )
    assert league.stages.get(name="Finals").order == 3


def test_stage_create_rejects_cross_tournament_abbrev(client):
    """Posting to /t/<A>/leagues/<IR>/stages/new/ must 404 if league IR
    belongs to a different tournament B — the _LeagueScopedMixin
    lookup is scoped by tournament, not global abbrev."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(abbrev="IR")  # different tournament
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: five new tests fail at the `_Stub` response.

- [ ] **Step 3: Add `StageCreateView` to `core/league_views.py`**

Update imports:

```python
from core.forms import (
    LeagueCreateForm,
    LeagueUpdateForm,
    StageCreateForm,
    StageUpdateForm,
)
```

Append after `LeagueReorderView`:

```python
class StageCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new stage within a league. Host-only.

    ``league_app`` is hardcoded to the string ``"soccer"`` — v1
    supports exactly one league app; #38 replaces this literal with
    a registry lookup. ``order`` is set to max(existing)+1.
    ``status`` stays at the model default.
    """

    form_class = StageCreateForm
    template_name = "stage/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New stage in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        league = self.get_league()
        form.instance.league = league
        form.instance.league_app = "soccer"
        current_max = league.stages.aggregate(m=Max("order"))["m"] or 0
        form.instance.order = current_max + 1
        self.object = form.save()
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
        )
```

- [ ] **Step 4: Swap the `_Stub`**

```python
    path(
        "leagues/<str:abbrev>/stages/new/",
        league_views.StageCreateView.as_view(),
        name="stage_create",
    ),
```

- [ ] **Step 5: Create the template**

Create `templates/stage/form.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ form_title }}</h2>
<form method="post" novalidate>
  {% csrf_token %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">{{ submit_label }}</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: 5 passed.

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/stage/form.html core/tests/test_stage_views.py
git commit -F - <<'EOF'
feat(core): add StageCreateView (#11)

Previously stage_create pointed at a _Stub. This commit fills it
in. New stages inherit league from the URL, get league_app set
to the v1-hardcoded "soccer" string, and get order = max+1
auto-appended — the host reorders via drag-drop afterwards.

- Add StageCreateView composing _LeagueScopedMixin
- Wire /t/<slug>/leagues/<abbrev>/stages/new/ to the real view
- Add templates/stage/form.html as the shared create/edit form
- Add 5 view tests covering auth, permission, defaults, auto-
  appended order, and cross-tournament 404
EOF
```

---

## Task 12 — `StageUpdateView`

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Modify: `core/tests/test_stage_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_stage_views.py`:

```python
# ---------------------------------------------------------------------------
# StageUpdateView
# ---------------------------------------------------------------------------


def test_stage_update_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_update_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_stage_update_host_renames_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, name="Original", stage_type=STAGE_TYPE_ROUND_ROBIN)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(
        url, {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert stage.name == "Renamed"
    assert stage.stage_type == STAGE_TYPE_SWISS


def test_stage_update_rejects_pk_from_different_league(client):
    """A stage's pk must belong to the URL's <abbrev> league or 404."""
    t = TournamentFactory(is_public=False)
    league_ir = LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    stage_in_vis = StageFactory(league=league_vis)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage_in_vis.pk},
    )
    response = client.get(url)
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: four new tests fail.

- [ ] **Step 3: Add `StageUpdateView`**

Append to `core/league_views.py`:

```python
class StageUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a stage. Host-only. URL carries both <abbrev> and <pk>;
    the view enforces that the stage belongs to the league so URL
    tampering ("edit pk=42 under league=IR even though pk=42 is in
    league=VIS") 404s instead of quietly editing the wrong row.
    """

    form_class = StageUpdateForm
    template_name = "stage/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit stage: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )
```

- [ ] **Step 4: Swap the `_Stub`**

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/edit/",
        league_views.StageUpdateView.as_view(),
        name="stage_edit",
    ),
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add core/league_views.py core/tournament_urls.py core/tests/test_stage_views.py
git commit -F - <<'EOF'
feat(core): add StageUpdateView (#11)

Previously stage_edit pointed at a _Stub. The view's get_queryset
scopes to self.get_league().stages so a URL carrying a <pk> that
belongs to a different league 404s instead of silently editing
the wrong row — a tamper-resistant composition of the <abbrev>
and <pk> URL kwargs.

- Add StageUpdateView composing _LeagueScopedMixin
- Wire /t/<slug>/leagues/<abbrev>/stages/<int:pk>/edit/
- Add 4 view tests covering auth, permission, happy-path rename
  with stage_type change, and cross-league pk 404
EOF
```

---

## Task 13 — `StageDeleteView`

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/stage/delete.html`
- Modify: `core/tests/test_stage_views.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_stage_views.py`:

```python
# ---------------------------------------------------------------------------
# StageDeleteView
# ---------------------------------------------------------------------------


def test_stage_delete_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_delete_host_gets_confirmation_page(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, name="Groups")
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Groups" in response.content


def test_stage_delete_host_deletes_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(url)
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    assert league.stages.count() == 0


def test_stage_delete_cascades_soccer_config(client):
    """SoccerStageConfig is CASCADE-linked to Stage via OneToOne.
    Deleting the stage takes the config with it."""
    from soccer.tests.factories import SoccerStageConfigFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage)

    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    client.post(url)
    assert league.stages.count() == 0


def test_stage_delete_rejects_pk_from_different_league(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    stage_in_vis = StageFactory(league=league_vis)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage_in_vis.pk},
    )
    response = client.get(url)
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: five new tests fail.

- [ ] **Step 3: Add `StageDeleteView`**

Append to `core/league_views.py`:

```python
class StageDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a stage. Host-only. Single-button confirmation — the
    blast radius is narrower than a League (no PROTECTed inbound
    references in v1). ProtectedError catch is future-proofing for
    #20's Match.stage (expected PROTECT); today the except branch is
    unreachable.
    """

    template_name = "stage/delete.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.object
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This stage cannot be deleted because it has "
                "protected references. Resolve those first."
            )
            return self.render_to_response(ctx)
```

- [ ] **Step 4: Swap the `_Stub`**

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/delete/",
        league_views.StageDeleteView.as_view(),
        name="stage_delete",
    ),
```

- [ ] **Step 5: Create the template**

Create `templates/stage/delete.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Delete stage: {{ stage.name }}</h2>

<div class="alert alert-warning">
  <strong>This action cannot be undone.</strong>
  Deleting this stage will also remove:
  <ul class="mb-0">
    <li>{{ stage.entries.count }} stage entry/entries</li>
    {% if stage.soccer_config %}<li>The soccer configuration for this stage</li>{% endif %}
  </ul>
</div>

{% if delete_error %}
  <div class="alert alert-danger" role="alert">{{ delete_error }}</div>
{% endif %}

<form method="post" novalidate>
  {% csrf_token %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-danger">Delete stage</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_stage_views.py -v`
Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add core/league_views.py core/tournament_urls.py templates/stage/delete.html core/tests/test_stage_views.py
git commit -F - <<'EOF'
feat(core): add StageDeleteView (#11)

Previously stage_delete pointed at a _Stub. Stage delete is a
single-button confirmation — no typed-abbrev gate because Stage's
blast radius is narrower than League (no PROTECTed inbound
references in v1) and mixing two delete patterns for adjacent
actions was judged unnecessary UX weight in the spec.

The ProtectedError catch is future-proofing for #20's expected
Match.stage PROTECT; today the except branch is unreachable but
activates automatically when #20 lands without further view edits.

- Add StageDeleteView with single-button POST flow
- Wire /t/<slug>/leagues/<abbrev>/stages/<int:pk>/delete/
- Add templates/stage/delete.html with stage-cascade listing
  (stage entries + optional soccer config)
- Add 5 view tests covering auth, confirmation page, happy path,
  soccer-config cascade, and cross-league 404
EOF
```

---

## Task 14 — `StageReorderView`

**Files:**
- Modify: `core/league_views.py`
- Modify: `core/tournament_urls.py`
- Modify: `core/tests/test_reorder.py`

- [ ] **Step 1: Append the failing tests**

Append to `core/tests/test_reorder.py`:

```python
# ---------------------------------------------------------------------------
# StageReorderView
# ---------------------------------------------------------------------------


def test_stage_reorder_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url, data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 302


def test_stage_reorder_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url, data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 403


def test_stage_reorder_full_reverse(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    s1 = StageFactory(league=league, order=1)
    s2 = StageFactory(league=league, order=2)
    s3 = StageFactory(league=league, order=3)
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [s3.pk, s2.pk, s1.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    s1.refresh_from_db()
    s2.refresh_from_db()
    s3.refresh_from_db()
    assert s3.order == 1
    assert s2.order == 2
    assert s1.order == 3


def test_stage_reorder_rejects_ids_from_other_league(client):
    t = TournamentFactory(is_public=False)
    league_ir = LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    s1 = StageFactory(league=league_ir, order=1)
    s_foreign = StageFactory(league=league_vis, order=1)
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [s1.pk, s_foreign.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert s_foreign.pk in body["detail"]["extra"]


def test_stage_reorder_cross_tournament_abbrev_404s(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(abbrev="IR")  # different tournament
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url, data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_reorder.py -v`
Expected: five new tests fail at the `_Stub`.

- [ ] **Step 3: Add `StageReorderView`**

Append to `core/league_views.py`:

```python
class StageReorderView(HostRequiredMixin, _LeagueScopedMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder stages within
    a league. Same shape as LeagueReorderView; scope differs
    (self.get_league().stages vs self.tournament.leagues).
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if (
            not isinstance(ordered_ids, list)
            or not all(isinstance(x, int) for x in ordered_ids)
        ):
            return JsonResponse({"error": "malformed_body"}, status=400)

        queryset = self.get_league().stages.all()
        current_ids = set(queryset.values_list("pk", flat=True))
        submitted_ids = set(ordered_ids)

        missing = sorted(current_ids - submitted_ids)
        extra = sorted(submitted_ids - current_ids)
        if missing or extra:
            return JsonResponse(
                {
                    "error": "id_set_mismatch",
                    "detail": {"missing": missing, "extra": extra},
                },
                status=400,
            )

        with transaction.atomic():
            _reindex_order_inner(queryset, ordered_ids)

        return HttpResponse(status=204)
```

- [ ] **Step 4: Swap the `_Stub`**

```python
    path(
        "leagues/<str:abbrev>/stages/reorder/",
        league_views.StageReorderView.as_view(),
        name="stage_reorder",
    ),
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_reorder.py -v`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add core/league_views.py core/tournament_urls.py core/tests/test_reorder.py
git commit -F - <<'EOF'
feat(core): add StageReorderView (#11)

Previously stage_reorder pointed at a _Stub. StageReorderView
mirrors LeagueReorderView's shape (JSON body, 204 on success, 400
with documented error shapes) but scopes the queryset to
self.get_league().stages so a pk from a different league in the
same tournament returns id_set_mismatch with the foreign pk in
detail.extra, and a <abbrev> that doesn't exist in this
tournament returns 404 at the _LeagueScopedMixin layer.

- Add StageReorderView reusing _reindex_order_inner from #11's
  LeagueReorderView
- Wire /t/<slug>/leagues/<abbrev>/stages/reorder/
- Add 5 endpoint tests covering auth, permission, happy-path
  full-reverse, cross-league id rejection, and cross-tournament
  404
EOF
```

---

## Task 15 — Nav wiring + remove `_Stub` class

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `core/league_views.py`

- [ ] **Step 1: Verify the nav item flip works end-to-end**

There are no new tests for this task — the nav's behaviour is already covered indirectly by the `_base_tournament.html` rendering in every other test. This step just confirms the existing tests don't rely on the `Leagues` nav item being disabled.

Run: `uv run pytest -q`
Expected: all tests pass with the existing (unchanged) nav config.

- [ ] **Step 2: Flip the `Leagues` nav item and remove the `Stages` item**

Open `core/tournament_views.py`. Find the `_BASE_NAV_ITEMS` tuple around line 59:

```python
_BASE_NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("Dashboard", "tournament:dashboard", True),
    NavItem("Venues", None, False, tracking_issue=13),
    NavItem("Leagues", None, False, tracking_issue=11),
    NavItem("Stages", None, False, tracking_issue=11),
    NavItem("Teams", None, False, tracking_issue=12),
    ...
)
```

Replace with:

```python
_BASE_NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("Dashboard", "tournament:dashboard", True),
    NavItem("Venues", None, False, tracking_issue=13),
    NavItem("Leagues", "tournament:league_list", True),
    NavItem("Teams", None, False, tracking_issue=12),
    NavItem("Referees", None, False, tracking_issue=17),
    NavItem("Schedule", None, False, tracking_issue=26),
    NavItem("Matches", None, False, tracking_issue=27),
    NavItem("Standings", None, False, tracking_issue=30),
    NavItem("Publish", None, False, tracking_issue=30),
)
```

(The `Stages` line is deleted — the spec §8 decision.)

- [ ] **Step 3: Remove the `_Stub` placeholder class**

Open `core/league_views.py`. Delete the `_Stub` class block — every URL now points at a real view.

Verify that `_Stub` is not imported or referenced anywhere else. Use your editor's project-wide search, or ripgrep if available:

```bash
rg "_Stub" core/ templates/
```

Expected: no matches.

- [ ] **Step 4: Run the full test suite**

Run: `uv run pytest -q`
Expected: all tests pass. No nav-related regressions because the template handles both `enabled=True` (renders a link) and `enabled=False` (renders a disabled label) cases via the existing `{% if item.enabled %}` conditional.

- [ ] **Step 5: Run a smoke server check**

Run: `uv run python manage.py check`
Expected: `System check identified no issues (0 silenced).`

Run: `uv run python manage.py runserver 127.0.0.1:8001` in a separate terminal, then in a browser:
1. Log in as a superuser (or create one via `createsuperuser`).
2. Create a tournament via `/tournaments/new/`.
3. From the dashboard, click `Leagues` in the left nav — should land on `/t/<slug>/leagues/`.
4. Create a league; verify redirect to detail page.
5. Create two more leagues; drag to reorder; reload and confirm the new order persisted.
6. Inside a league, create two stages; drag to reorder; reload and confirm.
7. Delete a stage (single button); then try to delete a league with teams — verify the pre-check fires (need at least one Team via admin or shell).

Stop the server.

- [ ] **Step 6: Commit**

```bash
git add core/tournament_views.py core/league_views.py
git commit -F - <<'EOF'
feat(core): wire Leagues nav and remove #11 stub placeholder (#11)

Previously the left-nav's Leagues entry was disabled with
tracking_issue=11, and a Stages nav entry sat alongside it.
This commit flips Leagues to enabled (pointing at the new
league_list URL) and deletes Stages entirely per the spec
decision that stages are nested under leagues and have no
top-level view.

Also removes the _Stub placeholder class from
core.league_views that was used during task-by-task
implementation to keep templates compilable; every URL now
resolves to a real CBV.

- Flip NavItem("Leagues", ...) to enabled, pointing at
  tournament:league_list
- Delete NavItem("Stages", ...) line
- Remove _Stub class from core/league_views.py
EOF
```

---

## Self-review notes

This plan covers each acceptance criterion from the spec:

- **AC #1** (Host can add/edit/reorder/delete Leagues) — Tasks 3 (form), 4 (list), 5 (create), 7 (update), 8 (delete), 9 (reorder).
- **AC #2** (Host can add/edit/reorder/delete Stages) — Tasks 10 (form), 11 (create), 12 (update), 13 (delete), 14 (reorder), plus Task 6 (detail page listing stages).
- **AC #3** (Stage form exposes stage_type as a choices dropdown, sourced from league_app=soccer) — Task 10.
- **AC #4** (Changing stage order reindexes `order` safely) — Tasks 9 + 14 (two-pass reindex + atomicity test).
- **AC #5** (Deleting a League with existing teams/matches is PROTECTed with a clear error) — Task 8 (pre-check + ProtectedError catch).

Plus: Task 1 (audit-log), Task 2 (`_LeagueScopedMixin`), Task 15 (nav + stub cleanup).

No placeholder steps. Every code block contains the actual code to write; every test block contains the actual test. Type consistency is checked across tasks: `_LeagueScopedMixin.get_league()` appears identically in Tasks 2, 6, 7, 8, 11, 12, 13, 14. `_reindex_order_inner(queryset, ordered_ids)` has the same signature in Task 9 (definition) and Task 14 (reuse).
