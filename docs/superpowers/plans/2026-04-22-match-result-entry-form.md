# Match Result Entry Form Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the editor-facing HTML form at `/t/<slug>/matches/<code>/edit/` with optimistic-lock compare-and-swap, a 409 side-by-side conflict UX (Keep mine / Use theirs / Let me decide), mobile-responsive score panels, and a stopgap dashboard entry point (issue #27).

**Architecture:** One Django class-based view (`MatchEditView`) backed by a single ModelForm (`MatchResultForm`). The POST path bypasses `ModelForm.save()` and uses `Match.objects.filter(pk, version=v).update(...)` inside `transaction.atomic()` per spec §10.5. On zero-row updates the view re-renders a conflict template that preserves the user's submission in hidden fields and in the editable form inputs. `django-auditlog` supplies the "who changed it and when" banner. A small vanilla JS file (`match_stepper.js`) enhances numeric goal inputs with +/− buttons; everything works without JS.

**Tech Stack:** Python 3.14, Django 6.0.x, pytest / pytest-django, factory-boy, `django-auditlog`, Bootstrap 5 (already wired), vanilla JS.

**Spec:** `docs/superpowers/specs/2026-04-22-match-result-entry-form-design.md`

---

## File Structure

**Create:**
- `soccer/forms.py` — `MatchResultForm` and `_NumericStepperWidget`.
- `soccer/views.py` — `MatchEditView`.
- `templates/soccer/match_edit.html` — main form template.
- `templates/soccer/match_edit_conflict.html` — 409 conflict re-render (extends `match_edit.html`).
- `templates/soccer/match_edit_terminal.html` — read-only view for terminal statuses.
- `static/js/match_stepper.js` — stepper enhancer.
- `soccer/tests/test_match_result_form.py` — form-unit tests.
- `soccer/tests/test_match_edit_view.py` — view-integration tests.

**Modify:**
- `soccer/urls.py` — populate with the single edit route.
- `rcj_scoreboard/urls.py` — mount `soccer.urls` under `/t/<slug>/` as a sibling of `core.tournament_urls`.
- `core/tournament_views.py` — `TournamentDashboardView` adds `recent_scheduled_matches` context and handles a POST "jump to code".
- `templates/tournament/dashboard.html` — add the stopgap "Enter a result" panel (editor-gated).
- `core/tests/test_tournament_views.py` — augment with dashboard stopgap tests.

**Imports reference (correct):**
- `from soccer.fixtures import resolve_downstream_placeholders`
- `from core.mixins import EditorRequiredMixin`
- `from core.tests.factories import UserFactory, TournamentMembershipFactory, TournamentFactory, LeagueFactory, StageFactory, TeamFactory`
- `from soccer.tests.factories import MatchFactory`
- `Match.Status` has values `SCHEDULED`, `COMPLETED`, `FORFEITED`, `CANCELLED`, `WITHDRAWN_FORFEIT`.
- `TournamentMembership.role` takes strings `"host"` or `"editor"`.
- Tournament points: `tournament.points_win`, `tournament.points_draw`, `tournament.points_loss`.

---

## Task 1: `_NumericStepperWidget` + `MatchResultForm` field wiring

**Files:**
- Create: `soccer/forms.py`
- Create: `soccer/tests/test_match_result_form.py`

- [ ] **Step 1: Write failing test for widget CSS class + input attrs**

Create `soccer/tests/test_match_result_form.py`:

```python
"""Unit tests for the match-result ModelForm and its stepper widget."""

import pytest

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _build_match(status=Match.Status.SCHEDULED, **kwargs):
    """Return a persisted Match in ``status`` with home/away teams set."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=status,
        **kwargs,
    )


class TestNumericStepperWidget:
    def test_widget_sets_numeric_inputmode_and_min(self):
        widget = _NumericStepperWidget()
        attrs = widget.build_attrs({})
        assert attrs["inputmode"] == "numeric"
        assert attrs["min"] == "0"
        assert "match-stepper-input" in attrs["class"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestNumericStepperWidget -v`
Expected: `ImportError: cannot import name '_NumericStepperWidget' from 'soccer.forms'`

- [ ] **Step 3: Implement the widget**

Create `soccer/forms.py`:

```python
"""Forms for the soccer app — starting with the match-result edit form (#27)."""

from __future__ import annotations

from django import forms

from soccer.models import Match


class _NumericStepperWidget(forms.NumberInput):
    """``<input type="number">`` styled for a +/- stepper on mobile.

    The sibling +/- buttons are emitted by the template (not the widget)
    so that a ``match_edit.html`` consumer can position them in a
    Bootstrap input-group without fighting widget output. The widget's
    only job is to guarantee the CSS hook the JS enhancer selects on
    and the mobile-keyboard hint.
    """

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs.setdefault("inputmode", "numeric")
        attrs.setdefault("min", "0")
        existing = attrs.get("class", "")
        attrs["class"] = f"{existing} match-stepper-input".strip()
        return attrs
```

- [ ] **Step 4: Run widget tests — should pass**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestNumericStepperWidget -v`
Expected: PASS

- [ ] **Step 5: Write failing tests for `MatchResultForm` initial state**

Append to `soccer/tests/test_match_result_form.py`:

```python
class TestMatchResultFormInit:
    def test_status_choices_limited_to_allowed_transitions_from_scheduled(self):
        match = _build_match(status=Match.Status.SCHEDULED)
        form = MatchResultForm(instance=match)
        values = {value for value, _label in form.fields["status"].choices}
        # Allowed from scheduled: scheduled (identity), completed, forfeited,
        # cancelled. withdrawn_forfeit is excluded (auto-only).
        assert values == {"scheduled", "completed", "forfeited", "cancelled"}

    def test_status_choices_limited_to_amend_from_completed(self):
        match = _build_match(status=Match.Status.COMPLETED, home_goals=2, away_goals=1)
        form = MatchResultForm(instance=match)
        values = {value for value, _label in form.fields["status"].choices}
        assert values == {"completed"}

    def test_hidden_version_matches_instance(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        assert form.fields["version"].initial == match.version
        widget = form.fields["version"].widget
        assert isinstance(widget, forms.HiddenInput)

    def test_goals_widgets_are_stepper(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        assert isinstance(form.fields["home_goals"].widget, _NumericStepperWidget)
        assert isinstance(form.fields["away_goals"].widget, _NumericStepperWidget)

    def test_goals_are_optional_at_form_level(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        # Required-ness is dynamic (status-driven in clean()); at the
        # field level both are optional so "scheduled" / "cancelled"
        # submits don't spuriously reject a blank input.
        assert form.fields["home_goals"].required is False
        assert form.fields["away_goals"].required is False
```

- [ ] **Step 6: Run the init tests — they should fail**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestMatchResultFormInit -v`
Expected: FAIL (`MatchResultForm` does not exist yet).

- [ ] **Step 7: Implement `MatchResultForm` initialization**

Append to `soccer/forms.py`:

```python
class MatchResultForm(forms.ModelForm):
    """Editor-facing form for entering a match result.

    Exposes only the allowed next-statuses per spec §5.2 (minus
    ``withdrawn_forfeit`` which is auto-only). Goals are form-level
    optional; status-driven required-ness is enforced in ``clean``.
    The ``version`` hidden field carries the optimistic-lock cookie —
    the view reads it before attempting the CAS update.

    This form does NOT call ``save()`` — ``.save()`` bumps version via
    the ORM path, which the view cannot use (CAS must go through
    ``filter(pk, version=v).update(...)``). Callers read
    ``form.cleaned_data`` and build the update payload themselves.
    """

    forfeit_side = forms.ChoiceField(
        choices=[
            ("home", "Home forfeits (home 0 : away gets points_win)"),
            ("away", "Away forfeits (home gets points_win : away 0)"),
        ],
        required=False,
        widget=forms.RadioSelect,
    )
    version = forms.IntegerField(widget=forms.HiddenInput, min_value=0)

    class Meta:
        model = Match
        fields = ["home_goals", "away_goals", "status", "comment"]
        widgets = {
            "home_goals": _NumericStepperWidget(),
            "away_goals": _NumericStepperWidget(),
            "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 2000}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance: Match = self.instance
        allowed = Match._ALLOWED_NEXT_STATUS[instance.status] - {
            Match.Status.WITHDRAWN_FORFEIT,
        }
        # Preserve Match.Status enum order for stable UI rendering.
        ordered = [s for s in Match.Status if s in allowed]
        self.fields["status"].choices = [(s.value, s.label) for s in ordered]
        self.fields["home_goals"].required = False
        self.fields["away_goals"].required = False
        self.fields["version"].initial = instance.version
```

- [ ] **Step 8: Run the init tests — they should pass**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestMatchResultFormInit -v`
Expected: PASS (all 5 tests).

- [ ] **Step 9: Commit**

```bash
git add soccer/forms.py soccer/tests/test_match_result_form.py
git commit -F - <<'EOF'
feat(soccer): #27 add MatchResultForm skeleton + stepper widget

Introduces the editor-facing form for match result entry. The form
exposes only status transitions on the §5.2 allowlist (minus
withdrawn_forfeit), pins goals as form-level optional so status-driven
required-ness can live in clean(), and uses a numeric stepper widget
that emits an inputmode=numeric hint + a CSS hook the future JS
enhancer keys off.

- Add `_NumericStepperWidget` subclass of NumberInput
- Add `MatchResultForm` with hidden version + forfeit_side radios
- Cover widget attrs and form field wiring with unit tests
EOF
```

---

## Task 2: `MatchResultForm.clean` — status-driven validation

**Files:**
- Modify: `soccer/forms.py` (add `clean`)
- Modify: `soccer/tests/test_match_result_form.py` (add `TestMatchResultFormClean`)

- [ ] **Step 1: Write failing tests for clean() behaviour**

Append to `soccer/tests/test_match_result_form.py`:

```python
class TestMatchResultFormClean:
    def _bound(self, match, **post):
        data = {
            "version": match.version,
            "status": post.pop("status", match.status),
            "home_goals": post.pop("home_goals", ""),
            "away_goals": post.pop("away_goals", ""),
            "forfeit_side": post.pop("forfeit_side", ""),
            "comment": post.pop("comment", ""),
        }
        data.update(post)
        return MatchResultForm(data, instance=match)

    def test_completed_requires_both_goals(self):
        match = _build_match()
        form = self._bound(match, status="completed")
        assert not form.is_valid()
        assert "home_goals" in form.errors
        assert "away_goals" in form.errors

    def test_completed_with_goals_is_valid(self):
        match = _build_match()
        form = self._bound(match, status="completed", home_goals=3, away_goals=2)
        assert form.is_valid(), form.errors

    def test_forfeited_requires_side(self):
        match = _build_match()
        form = self._bound(match, status="forfeited", home_goals=0, away_goals=0)
        assert not form.is_valid()
        assert "forfeit_side" in form.errors

    def test_forfeited_with_side_and_goals_is_valid(self):
        match = _build_match()
        form = self._bound(
            match, status="forfeited", home_goals=0, away_goals=0, forfeit_side="home",
        )
        assert form.is_valid(), form.errors

    def test_forfeited_without_goals_errors(self):
        match = _build_match()
        form = self._bound(match, status="forfeited", forfeit_side="home")
        assert not form.is_valid()
        assert "home_goals" in form.errors
        assert "away_goals" in form.errors

    def test_scheduled_nulls_goal_fields(self):
        match = _build_match()
        form = self._bound(match, status="scheduled", home_goals=5, away_goals=2)
        assert form.is_valid(), form.errors
        # Spec: scheduled means clean slate; clean() nulls out goals
        # so the view's payload builder does not try to write them.
        assert form.cleaned_data["home_goals"] is None
        assert form.cleaned_data["away_goals"] is None

    def test_cancelled_nulls_goal_fields(self):
        match = _build_match()
        form = self._bound(match, status="cancelled", home_goals=1, away_goals=1)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["home_goals"] is None
        assert form.cleaned_data["away_goals"] is None

    def test_comment_whitespace_stripped(self):
        match = _build_match()
        form = self._bound(match, status="scheduled", comment="  hi  ")
        assert form.is_valid(), form.errors
        assert form.cleaned_data["comment"] == "hi"
```

- [ ] **Step 2: Run the tests — they should fail**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestMatchResultFormClean -v`
Expected: multiple failures (no `clean` yet + scheduled/cancelled do not null out).

- [ ] **Step 3: Implement `clean`**

Append to `MatchResultForm` in `soccer/forms.py`:

```python
    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        hg, ag = cleaned.get("home_goals"), cleaned.get("away_goals")

        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            if hg is None:
                self.add_error("home_goals", "Required for this status.")
            if ag is None:
                self.add_error("away_goals", "Required for this status.")

        if status == Match.Status.FORFEITED and not cleaned.get("forfeit_side"):
            self.add_error("forfeit_side", "Choose which team forfeited.")

        if status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
            # Null these out so the view does not try to write them.
            # ``add_error`` is not needed — scheduled/cancelled inputs
            # that came in with goals were just UI leftovers.
            cleaned["home_goals"] = None
            cleaned["away_goals"] = None

        comment = cleaned.get("comment")
        if comment is not None:
            cleaned["comment"] = comment.strip()

        return cleaned
```

- [ ] **Step 4: Run clean() tests — they should pass**

Run: `uv run pytest soccer/tests/test_match_result_form.py::TestMatchResultFormClean -v`
Expected: PASS (all 8 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/forms.py soccer/tests/test_match_result_form.py
git commit -F - <<'EOF'
feat(soccer): #27 status-driven validation in MatchResultForm.clean

Previously the form only validated types; callers could submit a
`forfeited` status with no side, or `scheduled` with stray goal
values that would then require the view to know the form's domain
rules. This moves per-status required-ness and goal-nulling into
clean() so the view can treat cleaned_data as authoritative.

- Reject completed/forfeited without both goals set
- Reject forfeited without forfeit_side chosen
- Null goal fields on scheduled/cancelled (view-payload correctness)
- Trim whitespace on comment
EOF
```

---

## Task 3: Minimal view + URL wiring + GET template scaffolding

**Files:**
- Modify: `soccer/views.py` (currently empty)
- Modify: `soccer/urls.py` (currently empty)
- Modify: `rcj_scoreboard/urls.py` (mount `soccer.urls`)
- Create: `templates/soccer/match_edit.html` (minimal)
- Create: `templates/soccer/match_edit_terminal.html` (minimal)
- Create: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write failing test for URL resolution**

Create `soccer/tests/test_match_edit_view.py`:

```python
"""Integration tests for the match-result edit view (#27)."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _match_for_tournament():
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage, home_team=home, away_team=away,
        status=Match.Status.SCHEDULED,
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


class TestMatchEditURL:
    def test_url_reverses(self):
        tournament, match = _match_for_tournament()
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert (
            url
            == f"/t/{tournament.slug}/matches/{match.code}/edit/"
        )
```

- [ ] **Step 2: Run test — it should fail**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditURL -v`
Expected: `NoReverseMatch` — `soccer:match_edit` does not exist.

- [ ] **Step 3: Populate `soccer/urls.py`**

Replace the contents of `soccer/urls.py`:

```python
"""HTML URLs for the soccer app.

Mounted from ``rcj_scoreboard/urls.py`` under ``/t/<slug:slug>/`` as a
sibling of ``core.tournament_urls`` — both includes share the same
prefix and their pattern sets union.
"""

from django.urls import path

from soccer import views

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<str:code>/edit/",
        views.MatchEditView.as_view(),
        name="match_edit",
    ),
]
```

- [ ] **Step 4: Create a stub view so imports resolve**

Replace the contents of `soccer/views.py`:

```python
"""HTML views for the soccer app (#27)."""

from __future__ import annotations

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.models import Match


class MatchEditView(EditorRequiredMixin, View):
    """Per-match result entry form.

    Permission chain (via ``EditorRequiredMixin``):
    visibility → authentication → editor role.

    Terminal statuses (``cancelled``, ``withdrawn_forfeit``) render a
    read-only template; all other statuses render the editable form.
    """

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def get(self, request, *args, **kwargs):  # pragma: no cover — stub
        raise Http404

    def post(self, request, *args, **kwargs):  # pragma: no cover — stub
        raise Http404
```

- [ ] **Step 5: Mount `soccer.urls` in the root URLconf**

Modify `rcj_scoreboard/urls.py` — the existing `include("core.tournament_urls")` line sits at `path("t/<slug:slug>/", ...)`. Add a sibling line **immediately after it** so the prefix is shared:

```python
    path("t/<slug:slug>/", include("core.tournament_urls")),
    path("t/<slug:slug>/", include("soccer.urls")),
```

(Django resolves URL patterns top-to-bottom; adjacent includes with the same prefix are a standard pattern.)

- [ ] **Step 6: Run URL test — it should pass**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditURL -v`
Expected: PASS.

- [ ] **Step 7: Write failing test for GET rendering (editor sees form)**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestMatchEditGet:
    def test_editor_sees_form_with_hidden_version(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b'name="version"' in response.content
        assert b'type="hidden"' in response.content
        # Status select reflects the allowed transitions from scheduled.
        assert b'value="completed"' in response.content
        assert b'value="forfeited"' in response.content
        assert b'value="cancelled"' in response.content
        # withdrawn_forfeit must NOT appear as an option.
        assert b'value="withdrawn_forfeit"' not in response.content

    def test_terminal_status_renders_readonly(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Force the match into a terminal state via direct update
        # (model save() would reject the transition without the proper
        # chain). The CheckConstraint still allows 'cancelled' as a
        # status value.
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"terminal" in response.content.lower()
        # No form — terminal template has no submit button for the form.
        assert b'name="version"' not in response.content
```

- [ ] **Step 8: Run tests — they should fail**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditGet -v`
Expected: `Http404` (the stub raises).

- [ ] **Step 9: Implement `get()` on `MatchEditView`**

Replace the stub bodies in `soccer/views.py`:

```python
"""HTML views for the soccer app (#27)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404, render
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.forms import MatchResultForm
from soccer.models import Match

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})


class MatchEditView(EditorRequiredMixin, View):
    """Per-match result entry form."""

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {"tournament": self.tournament, "match": match},
            )
        form = MatchResultForm(instance=match)
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
        )
```

- [ ] **Step 10: Create minimal templates so GET renders**

Create `templates/soccer/match_edit.html`:

```django
{% extends "base.html" %}
{% load static %}

{% block title %}Edit {{ match.code }} — {{ tournament.name }}{% endblock %}

{% block content %}
<div class="container py-3">
  <h1 class="h3 mb-3">
    <span class="lg-code">{{ match.code }}</span>
    {{ match.stage.league.name }} · {{ match.stage.name }}
  </h1>

  {% include "soccer/_match_edit_meta.html" %}

  <form method="post" class="match-edit-form" novalidate>
    {% csrf_token %}
    {{ form.version }}
    {% include "soccer/_match_edit_form_body.html" %}
    <div class="mt-3 d-flex gap-2">
      <button type="submit" class="btn btn-primary">Save result</button>
      <a href="{% url 'tournament:dashboard' slug=tournament.slug %}" class="btn btn-outline-secondary">Cancel</a>
    </div>
  </form>
</div>

<script src="{% static 'js/match_stepper.js' %}" defer></script>
{% endblock %}
```

Create `templates/soccer/_match_edit_meta.html`:

```django
<div class="meta-row mb-3 text-muted small">
  {% if match.scheduled_start %}<span>Scheduled: {{ match.scheduled_start|date:"Y-m-d H:i" }}</span>{% endif %}
  {% if match.venue %}<span class="ms-3">Venue: {{ match.venue.short_name|default:match.venue.name }}</span>{% endif %}
</div>
<div class="meta-row mb-3">
  <span class="fw-semibold">{{ match.home_team.name|default:match.home_placeholder }}</span>
  <span class="mx-2 text-muted">vs</span>
  <span class="fw-semibold">{{ match.away_team.name|default:match.away_placeholder }}</span>
</div>
```

Create `templates/soccer/_match_edit_form_body.html`:

```django
<div class="row row-cols-1 row-cols-md-2 g-3">
  <div class="col">
    <div class="panel p-3">
      <div class="text-muted text-uppercase small">Home</div>
      <div class="h5 mb-2">{{ match.home_team.name|default:match.home_placeholder }}</div>
      <div class="input-group input-group-lg match-stepper">
        <button type="button" class="btn btn-outline-secondary js-stepper-dec" data-target="id_home_goals" aria-label="Decrease">−</button>
        {{ form.home_goals }}
        <button type="button" class="btn btn-outline-secondary js-stepper-inc" data-target="id_home_goals" aria-label="Increase">+</button>
      </div>
      {% if form.home_goals.errors %}<div class="invalid-feedback d-block">{{ form.home_goals.errors.0 }}</div>{% endif %}
    </div>
  </div>
  <div class="col">
    <div class="panel p-3">
      <div class="text-muted text-uppercase small">Away</div>
      <div class="h5 mb-2">{{ match.away_team.name|default:match.away_placeholder }}</div>
      <div class="input-group input-group-lg match-stepper">
        <button type="button" class="btn btn-outline-secondary js-stepper-dec" data-target="id_away_goals" aria-label="Decrease">−</button>
        {{ form.away_goals }}
        <button type="button" class="btn btn-outline-secondary js-stepper-inc" data-target="id_away_goals" aria-label="Increase">+</button>
      </div>
      {% if form.away_goals.errors %}<div class="invalid-feedback d-block">{{ form.away_goals.errors.0 }}</div>{% endif %}
    </div>
  </div>
</div>

<div class="mt-3">
  <label for="id_status" class="form-label fw-semibold">Status</label>
  {{ form.status }}
  {% if form.status.errors %}<div class="invalid-feedback d-block">{{ form.status.errors.0 }}</div>{% endif %}
</div>

<div class="mt-3 match-edit-forfeit" data-depends-on="id_status" data-show-when="forfeited">
  <label class="form-label fw-semibold">Forfeit side</label>
  {{ form.forfeit_side }}
  {% if form.forfeit_side.errors %}<div class="invalid-feedback d-block">{{ form.forfeit_side.errors.0 }}</div>{% endif %}
</div>

<div class="mt-3">
  <label for="id_comment" class="form-label fw-semibold">Comment</label>
  {{ form.comment }}
  {% if form.comment.errors %}<div class="invalid-feedback d-block">{{ form.comment.errors.0 }}</div>{% endif %}
</div>

{% for err in form.non_field_errors %}
  <div class="alert alert-danger mt-3">{{ err }}</div>
{% endfor %}
```

Create `templates/soccer/match_edit_terminal.html`:

```django
{% extends "base.html" %}

{% block title %}{{ match.code }} — {{ tournament.name }}{% endblock %}

{% block content %}
<div class="container py-3">
  <h1 class="h3 mb-3">
    <span class="lg-code">{{ match.code }}</span>
    {{ match.stage.league.name }} · {{ match.stage.name }}
  </h1>

  {% include "soccer/_match_edit_meta.html" %}

  <div class="alert alert-info">
    This match is in a <strong>terminal status</strong> ({{ match.get_status_display }}).
    A host must reopen it before any further edits can be made.
  </div>

  <table class="table table-sm w-auto">
    <tbody>
      <tr><th>Home goals</th><td>{{ match.home_goals|default_if_none:"—" }}</td></tr>
      <tr><th>Away goals</th><td>{{ match.away_goals|default_if_none:"—" }}</td></tr>
      <tr><th>Home points</th><td>{{ match.home_points|default_if_none:"—" }}</td></tr>
      <tr><th>Away points</th><td>{{ match.away_points|default_if_none:"—" }}</td></tr>
      <tr><th>Comment</th><td>{{ match.comment|default:"—" }}</td></tr>
    </tbody>
  </table>

  <a href="{% url 'tournament:dashboard' slug=tournament.slug %}" class="btn btn-outline-secondary">Back to dashboard</a>
</div>
{% endblock %}
```

- [ ] **Step 11: Run GET tests — they should pass**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditGet -v`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add soccer/views.py soccer/urls.py rcj_scoreboard/urls.py templates/soccer/ soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
feat(soccer): #27 MatchEditView GET + URL wiring

Previously there was no HTML entry point for match result edits. This
commit adds the URL, the view shell, and the first render paths:
editors see the result form; terminal-status rows (cancelled /
withdrawn_forfeit) render a read-only summary with a reopen hint.

- Wire soccer.urls under /t/<slug>/ as a sibling of tournament_urls
- Implement MatchEditView.get() with EditorRequiredMixin permission
- Add match_edit.html + _meta + _form_body partials + terminal template
- Integration tests for URL resolution, editor GET, terminal render
EOF
```

---

## Task 4: Permission / visibility tests

**Files:**
- Modify: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write failing tests for the permission matrix**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestMatchEditPermissions:
    def test_anonymous_redirects_to_login_on_public_tournament(self, client):
        tournament, match = _match_for_tournament()  # public=True
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        # Visibility check passes (public tournament) but the role
        # check kicks in; anonymous users hit the login redirect.
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_anonymous_404_on_private_tournament(self, client):
        tournament = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        # Private slug must 404 (no login redirect) so slug existence
        # does not leak.
        assert response.status_code == 404

    def test_non_member_of_private_tournament_404(self, client):
        tournament = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        outsider = UserFactory()
        client.force_login(outsider)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 404

    def test_host_of_tournament_is_also_allowed(self, client):
        tournament, match = _match_for_tournament()
        host = UserFactory()
        TournamentMembershipFactory(user=host, tournament=tournament, role="host")
        client.force_login(host)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
```

- [ ] **Step 2: Run — they should pass already**

The `EditorRequiredMixin` already does visibility → authentication → role gating. These tests pin the behaviour; expect PASS without code changes.

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPermissions -v`
Expected: PASS (4 tests).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
test(soccer): #27 pin permission matrix for match edit view

Pin the EditorRequiredMixin chain for the new view so any future
relaxation (e.g. accidental MRO changes) is caught: anonymous users
hit login on public tournaments, private-slug 404s are leak-free,
non-members of private tournaments 404, and hosts are also allowed.
EOF
```

---

## Task 5: POST happy path — CAS + placeholder propagation

**Files:**
- Modify: `soccer/views.py` (add `post`, helpers, payload builder)
- Modify: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write failing tests for happy submit (completed)**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestMatchEditPostHappy:
    def _post(self, client, tournament, match, **post):
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        data = {
            "version": post.pop("version", match.version),
            "status": post.pop("status", "completed"),
            "home_goals": post.pop("home_goals", "2"),
            "away_goals": post.pop("away_goals", "1"),
            "forfeit_side": post.pop("forfeit_side", ""),
            "comment": post.pop("comment", ""),
        }
        data.update(post)
        return client.post(url, data)

    def test_completed_submit_persists_result_and_bumps_version(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        before_version = match.version
        response = self._post(client, tournament, match, home_goals=3, away_goals=1)
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3
        assert match.away_goals == 1
        # Points auto-computed via model's _apply_auto_fills on a load
        # would happen through save(); with CAS we computed them in
        # the view. Home wins → (points_win, points_loss).
        assert match.home_points == tournament.points_win
        assert match.away_points == tournament.points_loss
        assert match.reported_by == editor
        assert match.reported_at is not None
        assert match.version == before_version + 1

    def test_cancel_clears_result_fields(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client, tournament, match,
            status="cancelled", home_goals="", away_goals="",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.CANCELLED
        assert match.home_goals is None
        assert match.away_goals is None
        assert match.home_points is None
        assert match.away_points is None
```

- [ ] **Step 2: Run tests — they should fail**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPostHappy -v`
Expected: FAIL (stub `post` raises `Http404`).

- [ ] **Step 3: Implement `post()` — happy path only**

Update `soccer/views.py`:

```python
"""HTML views for the soccer app (#27)."""

from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.fixtures import resolve_downstream_placeholders
from soccer.forms import MatchResultForm
from soccer.models import Match

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})


class MatchEditView(EditorRequiredMixin, View):
    """Per-match result entry form."""

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {"tournament": self.tournament, "match": match},
            )
        form = MatchResultForm(instance=match)
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
        )

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            raise Http404("Terminal matches cannot be POSTed to.")

        form = MatchResultForm(request.POST, instance=match)
        if not form.is_valid():
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )

        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)

        with transaction.atomic():
            updated = Match.objects.filter(
                pk=match.pk, version=submitted_version,
            ).update(**payload)
            if updated == 1:
                match.refresh_from_db()
                resolve_downstream_placeholders(match)
                messages.success(request, f"Result saved for {match.code}.")
                return redirect("tournament:dashboard", slug=self.tournament.slug)

        # Zero-row update: conflict path — implemented in Task 7.
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
            status=409,
        )

    def _build_payload(self, cleaned, match, user):
        """Translate cleaned form data into a Match.update(**kwargs) dict.

        - Points are auto-computed for completed, derived from
          forfeit_side for forfeited, and cleared for scheduled/
          cancelled.
        - ``reported_by`` / ``reported_at`` are server-set when status
          leaves ``scheduled``; cleared when returning to scheduled.
        """
        status = cleaned["status"]
        hg, ag = cleaned["home_goals"], cleaned["away_goals"]
        tournament = self.tournament

        payload = {
            "status": status,
            "home_goals": hg,
            "away_goals": ag,
            "comment": cleaned.get("comment", ""),
            "version": F("version") + 1,
        }

        if status == Match.Status.COMPLETED:
            payload["home_points"], payload["away_points"] = _auto_points(
                hg, ag, tournament,
            )
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        elif status == Match.Status.FORFEITED:
            if cleaned["forfeit_side"] == "home":
                payload["home_points"] = 0
                payload["away_points"] = tournament.points_win
            else:
                payload["home_points"] = tournament.points_win
                payload["away_points"] = 0
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        else:  # scheduled or cancelled
            payload["home_points"] = None
            payload["away_points"] = None
            payload["reported_by"] = None
            payload["reported_at"] = None

        return payload


def _auto_points(hg, ag, tournament):
    """Mirror ``Match._auto_points`` outside of save()."""
    if hg > ag:
        return (tournament.points_win, tournament.points_loss)
    if hg < ag:
        return (tournament.points_loss, tournament.points_win)
    return (tournament.points_draw, tournament.points_draw)
```

- [ ] **Step 4: Run happy-path tests**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPostHappy -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Add tests for forfeit flow and placeholder propagation**

Append to `soccer/tests/test_match_edit_view.py`:

```python
    def test_forfeit_home_sets_correct_points(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client, tournament, match,
            status="forfeited", forfeit_side="home",
            home_goals="0", away_goals="0",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.FORFEITED
        # Home forfeits → home loses → home 0 : away points_win
        assert match.home_points == 0
        assert match.away_points == tournament.points_win

    def test_forfeit_away_sets_correct_points(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client, tournament, match,
            status="forfeited", forfeit_side="away",
            home_goals="0", away_goals="0",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.home_points == tournament.points_win
        assert match.away_points == 0

    def test_completed_submit_propagates_to_placeholder(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)

        # Create a downstream match that references this match's code
        # via home_placeholder.
        downstream = MatchFactory(
            stage=match.stage,
            home_team=None,
            away_team=TeamFactory(league=match.stage.league),
            home_placeholder=f"Winner of {match.code}",
            status=Match.Status.SCHEDULED,
        )

        # Pre-wire the fixtures resolver: fake that the resolver
        # recognises the placeholder pattern. Real resolver logic is
        # covered by soccer/tests/test_fixtures_resolve.py — we only
        # need to pin that the resolver is called on the happy path.
        from unittest.mock import patch

        with patch("soccer.views.resolve_downstream_placeholders") as mock_resolve:
            self._post(client, tournament, match, home_goals=4, away_goals=1)

        assert mock_resolve.called
        called_match = mock_resolve.call_args[0][0]
        assert called_match.pk == match.pk
```

- [ ] **Step 6: Run — they should pass**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPostHappy -v`
Expected: PASS (5 tests).

- [ ] **Step 7: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
feat(soccer): #27 MatchEditView POST happy path with CAS

Implement the per-match result submission path per spec §10.5: build
an update payload from cleaned_data (status-driven points + server-set
reported_by/reported_at), run the CAS `filter(pk, version=v).update()`
inside atomic(), and call resolve_downstream_placeholders on success
so dependent bracket/group matches learn the winning team in the same
transaction.

- Auto-compute points for completed; derive from forfeit_side for
  forfeited; null them on scheduled/cancelled
- Clear reported_by/reported_at when returning to scheduled
- Redirect to tournament dashboard on success (match-detail is #30)
- Tests for completed, cancelled, forfeit (home/away), placeholder
  propagation call
EOF
```

---

## Task 6: Form-error re-render (illegal transitions, missing goals)

**Files:**
- Modify: `soccer/tests/test_match_edit_view.py`
- Modify: `soccer/views.py` (add in-memory state-machine defence)

- [ ] **Step 1: Write failing tests for invalid submits**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestMatchEditPostValidation:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_completed_without_goals_renders_field_errors(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.post(self._url(tournament, match), {
            "version": match.version, "status": "completed",
            "home_goals": "", "away_goals": "",
            "forfeit_side": "", "comment": "",
        })
        assert response.status_code == 200  # re-render
        assert b"Required for this status." in response.content
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED  # unchanged
        assert match.version == 0

    def test_illegal_transition_from_completed_is_blocked(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Push the match to completed via save() (legal transition).
        match.home_goals = 2
        match.away_goals = 1
        match.status = Match.Status.COMPLETED
        match.reported_by = editor
        match.reported_at = timezone_now()
        match.save()
        match.refresh_from_db()
        client.force_login(editor)
        # Try to move it back to scheduled — form only offers
        # 'completed' in the status choices, so a forged POST sends
        # status=scheduled. The form's ChoiceField rejects unknown
        # choices → field error, no DB change.
        response = client.post(self._url(tournament, match), {
            "version": match.version, "status": "scheduled",
            "home_goals": "2", "away_goals": "1",
            "forfeit_side": "", "comment": "",
        })
        assert response.status_code == 200
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
```

At the top of `soccer/tests/test_match_edit_view.py` add:

```python
from django.utils.timezone import now as timezone_now
```

- [ ] **Step 2: Run — they should pass**

The form's `ChoiceField` already rejects values outside `_ALLOWED_NEXT_STATUS`, and the form's `clean` already rejects missing goals on completed. Both tests pin existing behaviour.

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPostValidation -v`
Expected: PASS (2 tests).

- [ ] **Step 3: Add defence-in-depth — run `Match._validation_errors` before CAS**

The form's ChoiceField only catches statuses excluded from the dropdown. It does NOT catch invariants the model enforces (e.g. single-elim cannot tie). Wire a defensive re-check.

Update `post()` in `soccer/views.py` — between `form.is_valid()` and the CAS, add a pass that mutates an in-memory copy of the match, calls `Match._validation_errors()`, and surfaces any errors as non-field errors on the form:

Replace the block:

```python
        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)
```

with:

```python
        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)

        # Defence-in-depth: CAS bypasses Match.save(), which means the
        # model-level invariants in Match._validation_errors() also do
        # not run. Mirror the mutation onto an in-memory copy and run
        # the validator; any error surfaces as a form error.
        shadow = Match.objects.get(pk=match.pk)  # fresh row so version=current
        for key, value in payload.items():
            if key == "version":
                continue  # version is set by the ORM expression
            setattr(shadow, key, value)
        model_errors = shadow._validation_errors()
        if model_errors:
            for field, msgs in model_errors.items():
                for msg in msgs:
                    form.add_error(None if field == "__all__" else field, msg)
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )
```

- [ ] **Step 4: Write failing test that defence-in-depth catches single-elim tie**

Append to `TestMatchEditPostValidation`:

```python
    def test_single_elim_tie_is_rejected_by_model_invariant(self, client):
        from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        # Single-elim stage forbids tied completed scores.
        stage = StageFactory(league=league, stage_type="single_elim")
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(stage=stage, home_team=home, away_team=away)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(self._url(tournament, match), {
            "version": match.version, "status": "completed",
            "home_goals": "3", "away_goals": "3",
            "forfeit_side": "", "comment": "",
        })
        assert response.status_code == 200
        assert b"winner" in response.content.lower()
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
```

- [ ] **Step 5: Run — should pass with defence-in-depth in place**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditPostValidation::test_single_elim_tie_is_rejected_by_model_invariant -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
feat(soccer): #27 defence-in-depth for model invariants on CAS path

Previously the view ran form validation and then the CAS directly,
but the CAS bypasses Match.save() — so invariants living in
Match._validation_errors() (e.g. single-elim cannot tie) were not
re-checked. This commit runs those invariants against an in-memory
shadow row before committing, and surfaces any error as a form error
so the editor sees a clear message rather than a 500 downstream.

- Mirror payload onto a shadow Match and invoke _validation_errors
- Map dict-of-lists errors to form.add_error(field, msg)
- Tests for goals-missing, status-not-in-choices, single-elim tie
EOF
```

---

## Task 7: 409 conflict re-render (render template + preserve user submission)

**Files:**
- Modify: `soccer/views.py` (409 path)
- Create: `templates/soccer/match_edit_conflict.html`
- Modify: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write failing test for conflict render**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestMatchEditConflict:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_stale_submit_renders_409_with_both_values(self, client):
        tournament, match = _match_for_tournament()
        editor_a = UserFactory(email="alice@example.test")
        editor_b = UserFactory(email="bob@example.test")
        TournamentMembershipFactory(user=editor_a, tournament=tournament, role="editor")
        TournamentMembershipFactory(user=editor_b, tournament=tournament, role="editor")
        starting_version = match.version

        # A commits first (v0 → v1).
        client.force_login(editor_a)
        client.post(self._url(tournament, match), {
            "version": starting_version, "status": "completed",
            "home_goals": "5", "away_goals": "2",
            "forfeit_side": "", "comment": "",
        })
        match.refresh_from_db()
        assert match.home_goals == 5
        assert match.version == starting_version + 1

        # B still holds v0 locally, submits — must 409.
        client.force_login(editor_b)
        response = client.post(self._url(tournament, match), {
            "version": starting_version, "status": "completed",
            "home_goals": "6", "away_goals": "3",
            "forfeit_side": "", "comment": "B thinks 6:3",
        })
        assert response.status_code == 409
        content = response.content.decode()
        # Banner mentions Alice.
        assert "alice@example.test" in content
        # Current column shows Alice's numbers.
        assert "5" in content and "2" in content
        # User's submission preserved in form inputs (Bob's numbers).
        assert "6" in content and "3" in content
        # Hidden version now carries v1 so a resubmit lines up.
        assert f'value="{starting_version + 1}"' in content
        # Hidden user_* fields preserve the submission verbatim for
        # keep_mine.
        assert 'name="user_home_goals"' in content
        assert 'name="user_status"' in content
```

- [ ] **Step 2: Run — should fail**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditConflict::test_stale_submit_renders_409_with_both_values -v`
Expected: FAIL — current POST on stale version re-renders `match_edit.html` with status 409 but no banner, no hidden user_* fields.

- [ ] **Step 3: Replace the 409 fallback with a proper conflict render**

In `soccer/views.py`, import auditlog and replace the final `# Zero-row update` block in `post()`:

```python
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
```

Replace:

```python
        # Zero-row update: conflict path — implemented in Task 7.
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
            status=409,
        )
```

With:

```python
        return self._render_conflict(request, match, form.cleaned_data)

    def _render_conflict(self, request, match, user_submission):
        """Render the 409 template preserving the user's submission.

        Values the user typed survive in two places:

        1. The editable form below the banner (pre-filled with their
           values) — so "Let me decide" is a no-click workflow: the
           user edits whichever field and submits normally.
        2. Verbatim ``user_<field>`` hidden inputs — the server reads
           these when the user clicks "Keep mine" so stepper nudges
           in the editable form cannot drift the value.
        """
        current = Match.objects.select_related("reported_by").get(pk=match.pk)
        form = MatchResultForm(instance=current)
        # Override initial values with the user's submission so their
        # typed-in numbers survive.
        form.initial.update({
            "status": user_submission.get("status"),
            "home_goals": user_submission.get("home_goals"),
            "away_goals": user_submission.get("away_goals"),
            "forfeit_side": user_submission.get("forfeit_side", ""),
            "comment": user_submission.get("comment", ""),
            "version": current.version,
        })

        other_editor, other_timestamp = self._last_editor_info(current)

        context = {
            "tournament": self.tournament,
            "match": current,
            "form": form,
            "current_values": {
                "status": current.get_status_display(),
                "home_goals": current.home_goals,
                "away_goals": current.away_goals,
                "home_points": current.home_points,
                "away_points": current.away_points,
                "comment": current.comment,
            },
            "user_submission": user_submission,
            "other_editor": other_editor,
            "other_timestamp": other_timestamp,
        }
        return render(request, "soccer/match_edit_conflict.html", context, status=409)

    def _last_editor_info(self, match):
        """Return (editor_email, timestamp) for the banner.

        Prefers the most recent django-auditlog entry on this row. If
        auditlog is unavailable or empty (edge case), falls back to
        (match.reported_by.email, match.updated_at).
        """
        ct = ContentType.objects.get_for_model(Match)
        entry = (
            LogEntry.objects.filter(content_type=ct, object_pk=str(match.pk))
            .select_related("actor")
            .order_by("-timestamp")
            .first()
        )
        if entry and entry.actor:
            return entry.actor.email, entry.timestamp
        if match.reported_by:
            return match.reported_by.email, match.updated_at
        return "another editor", match.updated_at
```

- [ ] **Step 4: Create the conflict template**

Create `templates/soccer/match_edit_conflict.html`:

```django
{% extends "base.html" %}
{% load static %}

{% block title %}Conflict on {{ match.code }} — {{ tournament.name }}{% endblock %}

{% block content %}
<div class="container py-3">
  <h1 class="h3 mb-3">
    <span class="lg-code">{{ match.code }}</span>
    {{ match.stage.league.name }} · {{ match.stage.name }}
  </h1>

  <div class="alert alert-warning">
    <strong>⚠ Conflict.</strong>
    This match was just updated by <strong>{{ other_editor }}</strong>
    {% if other_timestamp %}({{ other_timestamp }}){% endif %}.
    Your entry has not been saved. Review both versions below and choose how to proceed.
  </div>

  <div class="row row-cols-1 row-cols-md-2 g-3 mb-3">
    <div class="col">
      <div class="panel p-3">
        <div class="text-muted text-uppercase small">Current (from {{ other_editor }})</div>
        <table class="table table-sm mb-0">
          <tbody>
            <tr><th>Status</th><td>{{ current_values.status }}</td></tr>
            <tr><th>Home goals</th><td>{{ current_values.home_goals|default_if_none:"—" }}</td></tr>
            <tr><th>Away goals</th><td>{{ current_values.away_goals|default_if_none:"—" }}</td></tr>
            <tr><th>Home points</th><td>{{ current_values.home_points|default_if_none:"—" }}</td></tr>
            <tr><th>Away points</th><td>{{ current_values.away_points|default_if_none:"—" }}</td></tr>
            <tr><th>Comment</th><td>{{ current_values.comment|default:"—" }}</td></tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="col">
      <div class="panel p-3">
        <div class="text-muted text-uppercase small">Your entry</div>
        <table class="table table-sm mb-0">
          <tbody>
            <tr><th>Status</th><td>{{ user_submission.status }}</td></tr>
            <tr><th>Home goals</th><td>{{ user_submission.home_goals|default_if_none:"—" }}</td></tr>
            <tr><th>Away goals</th><td>{{ user_submission.away_goals|default_if_none:"—" }}</td></tr>
            <tr><th>Forfeit side</th><td>{{ user_submission.forfeit_side|default:"—" }}</td></tr>
            <tr><th>Comment</th><td>{{ user_submission.comment|default:"—" }}</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <form method="post" class="match-edit-form" novalidate>
    {% csrf_token %}
    {{ form.version }}
    {# Verbatim record of the user's submission — read on keep_mine. #}
    <input type="hidden" name="user_status" value="{{ user_submission.status }}">
    <input type="hidden" name="user_home_goals" value="{{ user_submission.home_goals|default_if_none:'' }}">
    <input type="hidden" name="user_away_goals" value="{{ user_submission.away_goals|default_if_none:'' }}">
    <input type="hidden" name="user_forfeit_side" value="{{ user_submission.forfeit_side|default:'' }}">
    <input type="hidden" name="user_comment" value="{{ user_submission.comment|default:'' }}">

    <div class="mb-3 d-flex flex-wrap gap-2">
      <button type="submit" name="resolution" value="keep_mine" class="btn btn-warning">
        Keep mine (overwrite current)
      </button>
      <button type="submit" name="resolution" value="use_theirs" class="btn btn-secondary">
        Use theirs (discard my entry)
      </button>
    </div>

    <p class="text-muted small">Or — edit below and submit to merge:</p>
    {% include "soccer/_match_edit_form_body.html" %}
    <div class="mt-3">
      <button type="submit" name="resolution" value="manual" class="btn btn-primary">
        Save merged values
      </button>
    </div>
  </form>
</div>

<script src="{% static 'js/match_stepper.js' %}" defer></script>
{% endblock %}
```

- [ ] **Step 5: Run the conflict-render test**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditConflict::test_stale_submit_renders_409_with_both_values -v`
Expected: PASS.

- [ ] **Step 6: Write test for "Let me decide" (manual submit after conflict)**

Append to `TestMatchEditConflict`:

```python
    def test_let_me_decide_normal_submit_succeeds(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Manually bump version to simulate another write happening.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1, home_goals=4, away_goals=1,
            status="completed", home_points=tournament.points_win,
            away_points=tournament.points_loss, reported_by=editor,
            reported_at=timezone_now(),
        )
        current_version = match.version + 1

        # Editor submits "manual" with the new version and merged values.
        response = client.post(self._url(tournament, match), {
            "version": current_version,
            "status": "completed",
            "home_goals": "7", "away_goals": "2",
            "forfeit_side": "", "comment": "merged",
            "resolution": "manual",
        })
        assert response.status_code == 302  # success
        match.refresh_from_db()
        assert match.home_goals == 7
        assert match.version == current_version + 1
```

- [ ] **Step 7: Run — should pass (manual resolution = normal POST path)**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditConflict::test_let_me_decide_normal_submit_succeeds -v`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add soccer/views.py templates/soccer/match_edit_conflict.html soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
feat(soccer): #27 409 conflict re-render with side-by-side values

Previously a stale submit returned a plain 409 with the normal form
re-rendered — the editor lost context on who changed what. This
commit implements spec §9.7: the 409 page shows a "current vs yours"
panel, names the other editor from auditlog (with a fallback to
reported_by when auditlog is empty), preserves the user's submission
in both the editable form inputs and verbatim hidden user_<field>
nodes so neither clicking around nor hitting Keep mine can drift the
original numbers.

- Add _render_conflict and _last_editor_info helpers on MatchEditView
- Create match_edit_conflict.html extending base + reusing form body
- Tests: banner + current column + preserved user values; manual
  resolution (Let me decide) takes the normal POST path with the
  new version
EOF
```

---

## Task 8: 409 resolution dispatch (`keep_mine` / `use_theirs`)

**Files:**
- Modify: `soccer/views.py` (read `resolution`, branch)
- Modify: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write failing tests for keep_mine and use_theirs**

Append to `TestMatchEditConflict`:

```python
    def test_keep_mine_retries_successfully(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Simulate someone else having bumped the version.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1, home_goals=4, away_goals=1,
            status="completed", home_points=tournament.points_win,
            away_points=tournament.points_loss, reported_by=editor,
            reported_at=timezone_now(),
        )
        current_version = match.version + 1

        # Editor clicks "Keep mine" — server must use the user_* hidden
        # values and the new version.
        response = client.post(self._url(tournament, match), {
            "version": current_version,
            "status": "scheduled", "home_goals": "", "away_goals": "",
            "forfeit_side": "", "comment": "",
            "user_status": "completed",
            "user_home_goals": "9", "user_away_goals": "0",
            "user_forfeit_side": "", "user_comment": "my call",
            "resolution": "keep_mine",
        })
        assert response.status_code == 302
        match.refresh_from_db()
        # The user's values (9:0) win, not the editable-form values.
        assert match.home_goals == 9
        assert match.away_goals == 0
        assert match.comment == "my call"

    def test_use_theirs_writes_nothing(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Snapshot the current state.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1, home_goals=4, away_goals=1,
            status="completed", home_points=tournament.points_win,
            away_points=tournament.points_loss, reported_by=editor,
            reported_at=timezone_now(),
        )
        match.refresh_from_db()
        version_before = match.version

        response = client.post(self._url(tournament, match), {
            "version": version_before,
            "status": "completed", "home_goals": "9", "away_goals": "0",
            "forfeit_side": "", "comment": "",
            "resolution": "use_theirs",
        })
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.version == version_before  # no write
        assert match.home_goals == 4  # unchanged
```

- [ ] **Step 2: Run — they should fail**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditConflict -v -k "keep_mine or use_theirs"`
Expected: FAIL — `keep_mine` currently follows the manual path (discards user_* hidden fields), `use_theirs` tries to write.

- [ ] **Step 3: Branch on `resolution` at the top of `post()`**

Update `post()` in `soccer/views.py` — insert the new branch **before** `form = MatchResultForm(...)`:

```python
    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            raise Http404("Terminal matches cannot be POSTed to.")

        resolution = request.POST.get("resolution", "manual")
        if resolution == "use_theirs":
            messages.success(
                request, f"Kept the existing result for {match.code}."
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        if resolution == "keep_mine":
            return self._handle_keep_mine(request, match)

        # resolution == "manual" (normal POST or Let-me-decide submit)
        form = MatchResultForm(request.POST, instance=match)
        if not form.is_valid():
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )
        # ...rest of post() unchanged...
```

Also add the helper:

```python
    def _handle_keep_mine(self, request, match):
        """Resubmit using the verbatim ``user_<field>`` hidden values
        from the conflict page, with the current server version.

        This path lets the editor choose to overwrite what the other
        editor wrote without having to re-type anything. A still-racy
        write (third editor bumps version between render and click)
        re-enters the 409 flow — correct.
        """
        rebuilt = {
            "version": request.POST.get("version", ""),
            "status": request.POST.get("user_status", ""),
            "home_goals": request.POST.get("user_home_goals", ""),
            "away_goals": request.POST.get("user_away_goals", ""),
            "forfeit_side": request.POST.get("user_forfeit_side", ""),
            "comment": request.POST.get("user_comment", ""),
        }
        form = MatchResultForm(rebuilt, instance=match)
        if not form.is_valid():
            # The stored submission is somehow invalid — fall through
            # to the 409 render so the editor can fix it.
            return self._render_conflict(
                request, match,
                {k: rebuilt[k] for k in ["status", "home_goals", "away_goals",
                                          "forfeit_side", "comment"]},
            )

        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)
        with transaction.atomic():
            updated = Match.objects.filter(
                pk=match.pk, version=submitted_version,
            ).update(**payload)
            if updated == 1:
                match.refresh_from_db()
                resolve_downstream_placeholders(match)
                messages.success(request, f"Result saved for {match.code}.")
                return redirect("tournament:dashboard", slug=self.tournament.slug)
        return self._render_conflict(request, match, form.cleaned_data)
```

- [ ] **Step 4: Run the two new tests**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestMatchEditConflict -v`
Expected: PASS (all 4 conflict tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
feat(soccer): #27 wire Keep mine / Use theirs resolution branches

Previously all three resolution buttons on the 409 page fell through
to the same manual-submit path — Keep mine would unintentionally use
the editable form's current values instead of the user's verbatim
submission. This commit:

- Dispatches on POST["resolution"] at the top of post(): use_theirs
  redirects with no write; keep_mine rebuilds the form from the
  user_<field> hidden fields and retries the CAS with the new
  version; manual is the existing normal path
- A still-racy keep_mine (third editor lands between render and
  click) re-enters the 409 flow
- Tests pin both new paths: keep_mine persists the user's verbatim
  values; use_theirs writes nothing and redirects
EOF
```

---

## Task 9: Optimistic-lock race simulation test

**Files:**
- Modify: `soccer/tests/test_match_edit_view.py`

- [ ] **Step 1: Write the race-simulation test**

Append to `soccer/tests/test_match_edit_view.py`:

```python
class TestOptimisticLockRace:
    def test_two_cas_updates_with_same_version_only_one_wins(self, client):
        """Sequential but same-version CAS attempts: first wins, second
        returns zero rows updated — which is the signal the view uses
        to render the 409. No real threading needed; the contract is
        "filter(pk, version=v).update() returns 0 when v is stale"."""
        tournament, match = _match_for_tournament()
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        v0 = match.version

        first = Match.objects.filter(pk=match.pk, version=v0).update(
            home_goals=1, away_goals=0, status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor, reported_at=timezone_now(),
            version=v0 + 1,
        )
        second = Match.objects.filter(pk=match.pk, version=v0).update(
            home_goals=2, away_goals=0, status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor, reported_at=timezone_now(),
            version=v0 + 1,
        )
        assert first == 1
        assert second == 0

        match.refresh_from_db()
        # First write wins.
        assert match.home_goals == 1
        assert match.version == v0 + 1
```

- [ ] **Step 2: Run — should pass**

Run: `uv run pytest soccer/tests/test_match_edit_view.py::TestOptimisticLockRace -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_match_edit_view.py
git commit -F - <<'EOF'
test(soccer): #27 pin optimistic-lock CAS race contract

Two CAS updates targeting the same version return (1, 0) — first
commit wins, second sees zero rows updated. The view interprets a
zero-row return as "render the 409 template". No threading needed;
Django's ORM .update() on a non-matching WHERE is deterministic.
EOF
```

---

## Task 10: Stepper JS enhancer

**Files:**
- Create: `static/js/match_stepper.js`

- [ ] **Step 1: Implement the vanilla JS enhancer**

Create `static/js/match_stepper.js`:

```javascript
/**
 * Hooks up +/- buttons on match result entry forms (#27).
 *
 * Expected markup:
 *   <div class="input-group match-stepper">
 *     <button class="js-stepper-dec" data-target="id_home_goals">−</button>
 *     <input id="id_home_goals" class="match-stepper-input" min="0">
 *     <button class="js-stepper-inc" data-target="id_home_goals">+</button>
 *   </div>
 *
 * Works without the script too — the number input is always usable.
 */
(function () {
  function adjust(inputId, delta) {
    var input = document.getElementById(inputId);
    if (!input) return;
    var current = parseInt(input.value, 10);
    if (isNaN(current)) current = 0;
    var next = current + delta;
    if (next < 0) next = 0;
    input.value = next;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function wire(container) {
    container.querySelectorAll(".js-stepper-dec").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjust(btn.dataset.target, -1);
      });
    });
    container.querySelectorAll(".js-stepper-inc").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjust(btn.dataset.target, +1);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      wire(document);
    });
  } else {
    wire(document);
  }
})();
```

- [ ] **Step 2: Manual smoke test**

Run the dev server: `uv run manage.py runserver`

Navigate to `/t/<any-tournament>/matches/<any-match-code>/edit/` as an editor. Tap `+`/`−` — the score number should increment/decrement. Confirm the min=0 clamp (pressing `−` at 0 stays at 0).

If the manual smoke passes, no automated test is added (Selenium / Playwright are out of scope for v1). The spec explicitly flags the mobile-responsive test in the plan as a smoke-only step.

- [ ] **Step 3: Commit**

```bash
git add static/js/match_stepper.js
git commit -F - <<'EOF'
feat(soccer): #27 stepper JS enhancer for match goals inputs

Adds a ~30-line vanilla JS file that attaches +/- handlers to buttons
flanking a numeric input on the match edit form. Works without the
script too — the <input type="number"> is the primary control, so
unstyled or JS-disabled browsers fall through to a normal keyboard
input. No framework dependency; loads deferred from the edit
templates only.
EOF
```

---

## Task 11: Status-driven forfeit row visibility (tiny JS for the form)

**Files:**
- Modify: `static/js/match_stepper.js` (or new file — this plan adds to the same file since the scope is tiny)

The `_match_edit_form_body.html` partial renders the forfeit-side radios inside a `<div class="match-edit-forfeit" data-depends-on="id_status" data-show-when="forfeited">`. Add a tiny visibility toggle: show this block only when status == "forfeited". Without JS, the block is always visible — that's a minor cosmetic imperfection, acceptable for v1.

- [ ] **Step 1: Append to `static/js/match_stepper.js`**

```javascript
/**
 * Toggle the forfeit-side radio group on based on status select.
 *
 * Element: <div class="match-edit-forfeit" data-depends-on="id_status" data-show-when="forfeited">
 */
(function () {
  function syncVisibility(container, select) {
    var expected = container.dataset.showWhen;
    container.style.display = select.value === expected ? "" : "none";
  }

  function wire() {
    document.querySelectorAll(".match-edit-forfeit").forEach(function (container) {
      var selectId = container.dataset.dependsOn;
      var select = document.getElementById(selectId);
      if (!select) return;
      syncVisibility(container, select);
      select.addEventListener("change", function () {
        syncVisibility(container, select);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
```

- [ ] **Step 2: Manual smoke test**

On the edit page, toggle the status select between `completed` and `forfeited` — the forfeit-side radios appear/disappear accordingly.

- [ ] **Step 3: Commit**

```bash
git add static/js/match_stepper.js
git commit -F - <<'EOF'
feat(soccer): #27 hide forfeit-side radios unless status=forfeited

Small progressive-enhancement script that toggles the forfeit-side
block based on the status select. Without JS the block is always
visible — acceptable because the form's clean() ignores forfeit_side
on non-forfeit submits.
EOF
```

---

## Task 12: Dashboard stopgap — recent scheduled matches + code jump

**Files:**
- Modify: `core/tournament_views.py` (`TournamentDashboardView`)
- Modify: `templates/tournament/dashboard.html`
- Modify: `core/tests/test_tournament_views.py` (augment)

- [ ] **Step 1: Write failing test for the recent-scheduled panel**

Append to `core/tests/test_tournament_views.py` (if the file has class-based test organization, match the existing style; otherwise add a new test class):

```python
class TestDashboardResultsEntryStopgap:
    def test_editor_sees_recent_scheduled_matches(self, client):
        from core.tests.factories import (
            LeagueFactory, StageFactory, TeamFactory,
            TournamentFactory, TournamentMembershipFactory, UserFactory,
        )
        from soccer.tests.factories import MatchFactory
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, home_team=home, away_team=away,
        )
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert response.status_code == 200
        assert match.code.encode() in response.content

    def test_non_editor_does_not_see_panel(self, client):
        from core.tests.factories import (
            LeagueFactory, StageFactory, TeamFactory, TournamentFactory,
        )
        from soccer.tests.factories import MatchFactory
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, home_team=home, away_team=away,
        )
        # Anonymous visitor on a public tournament.
        response = client.get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert response.status_code == 200
        assert b"Enter a result" not in response.content
```

Add the import at the top of the file (if not already present):

```python
from django.urls import reverse
```

- [ ] **Step 2: Run — should fail**

Run: `uv run pytest core/tests/test_tournament_views.py::TestDashboardResultsEntryStopgap -v`
Expected: FAIL.

- [ ] **Step 3: Extend `TournamentDashboardView.get_context_data`**

In `core/tournament_views.py`, locate `TournamentDashboardView.get_context_data` and add the editor-gated context:

```python
from core.scopes import can_enter_results
from soccer.models import Match
```

Inside `get_context_data`:

```python
        context = super().get_context_data(**kwargs)
        # ...existing context additions...
        if can_enter_results(self.request.user, self.tournament):
            context["recent_scheduled_matches"] = list(
                Match.objects.filter(
                    stage__league__tournament=self.tournament,
                    status=Match.Status.SCHEDULED,
                )
                .select_related("home_team", "away_team", "stage__league")
                .order_by("scheduled_start", "stage__order", "sequence")[:10]
            )
            context["results_entry_enabled"] = True
        else:
            context["results_entry_enabled"] = False
        return context
```

- [ ] **Step 4: Add the panel to `templates/tournament/dashboard.html`**

Find an appropriate block in the existing dashboard template (wherever "host-vs-editor" sections already live) and add, gated on `results_entry_enabled`:

```django
{% if results_entry_enabled %}
  <section class="panel p-3 mb-3">
    <h2 class="h5">Enter a result</h2>
    <form method="post" action="{% url 'tournament:dashboard_jump_to_match' slug=tournament.slug %}" class="d-flex gap-2 mb-3">
      {% csrf_token %}
      <input type="text" name="code" class="form-control" placeholder="Match code (e.g. L001#1:01)" aria-label="Match code">
      <button type="submit" class="btn btn-primary">Go</button>
    </form>

    {% if recent_scheduled_matches %}
      <h3 class="h6 text-muted text-uppercase">Recent scheduled</h3>
      <ul class="list-group list-group-flush">
        {% for m in recent_scheduled_matches %}
          <li class="list-group-item d-flex justify-content-between align-items-center">
            <div>
              <a href="{% url 'soccer:match_edit' slug=tournament.slug code=m.code %}">
                <span class="lg-code">{{ m.code }}</span>
              </a>
              <span class="ms-2 text-muted">
                {{ m.home_team.name|default:m.home_placeholder }}
                vs
                {{ m.away_team.name|default:m.away_placeholder }}
              </span>
            </div>
            <small class="text-muted">{{ m.scheduled_start|date:"M d H:i"|default:"TBA" }}</small>
          </li>
        {% endfor %}
      </ul>
    {% else %}
      <p class="text-muted">No scheduled matches yet.</p>
    {% endif %}
  </section>
{% endif %}
```

- [ ] **Step 5: Add the jump-to-match view + URL**

Append to `core/tournament_views.py`:

```python
class DashboardJumpToMatchView(EditorRequiredMixin, View):
    """POST target for the dashboard's "Enter a result" code lookup.

    Redirects to the match edit view when the code resolves in this
    tournament; flashes an error and returns to the dashboard
    otherwise. Avoids leaking match existence across tournaments.
    """

    def post(self, request, *args, **kwargs):
        code = (request.POST.get("code") or "").strip()
        if not code:
            messages.error(request, "Enter a match code.")
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        exists = Match.objects.filter(
            stage__league__tournament=self.tournament, code=code,
        ).exists()
        if not exists:
            messages.error(request, f"No match with code {code!r} in this tournament.")
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        return redirect("soccer:match_edit", slug=self.tournament.slug, code=code)
```

Add the import at the top of the file if not already present:

```python
from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import View
from core.mixins import EditorRequiredMixin
from soccer.models import Match
```

Register the URL in `core/tournament_urls.py` (inside the `urlpatterns` list):

```python
    path(
        "enter-result/",
        tournament_views.DashboardJumpToMatchView.as_view(),
        name="dashboard_jump_to_match",
    ),
```

- [ ] **Step 6: Write the jump-to-code tests**

Append to `TestDashboardResultsEntryStopgap` in `core/tests/test_tournament_views.py`:

```python
    def test_jump_to_existing_code_redirects_to_edit(self, client):
        from core.tests.factories import (
            LeagueFactory, StageFactory, TeamFactory,
            TournamentFactory, TournamentMembershipFactory, UserFactory,
        )
        from soccer.tests.factories import MatchFactory
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            reverse("tournament:dashboard_jump_to_match", kwargs={"slug": tournament.slug}),
            {"code": match.code},
        )
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_jump_to_unknown_code_flashes_and_returns(self, client):
        from core.tests.factories import (
            TournamentFactory, TournamentMembershipFactory, UserFactory,
        )
        tournament = TournamentFactory(is_public=True)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            reverse("tournament:dashboard_jump_to_match", kwargs={"slug": tournament.slug}),
            {"code": "NOPE#1:01"},
        )
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "tournament:dashboard", kwargs={"slug": tournament.slug},
        )
```

- [ ] **Step 7: Run — all four dashboard tests should pass**

Run: `uv run pytest core/tests/test_tournament_views.py::TestDashboardResultsEntryStopgap -v`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add core/tournament_views.py core/tournament_urls.py templates/tournament/dashboard.html core/tests/test_tournament_views.py
git commit -F - <<'EOF'
feat(core): #27 dashboard stopgap for match result entry

Previously editors had no way to reach the new match-edit page
without typing the URL by hand. This commit adds a compact panel on
the tournament dashboard: a free-form code-jump form (POST →
resolves within the tournament or flashes) and a list of up to 10
`status=scheduled` matches ordered by scheduled_start, each linking
directly to its edit page. Panel is editor-gated (can_enter_results)
and will be removed once #28 ships the full results-entry grid.

- Add DashboardJumpToMatchView bound at /t/<slug>/enter-result/
- Extend TournamentDashboardView context with recent_scheduled_matches
  and results_entry_enabled
- Tests: editor sees panel + jump-to-code (existing + unknown);
  non-editor does not see panel
EOF
```

---

## Task 13: Final full-suite verification

**Files:**
- None (verification only)

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -x -q`
Expected: all tests pass. If anything unrelated regresses, stop and investigate — do not overwrite the failure.

- [ ] **Step 2: Run ruff**

Run: `uv run ruff check .` and `uv run ruff format --check .`
Expected: no findings. Fix any inline.

- [ ] **Step 3: Manual smoke**

Start the dev server: `uv run manage.py runserver`

As an editor, walk through:

1. Dashboard "Recent scheduled" → click a match → edit page loads.
2. Enter 3:1 → Save → redirects to dashboard with success flash.
3. Re-open same match → status is `completed`, only `completed` in the dropdown.
4. Simulate conflict: open two browser tabs on the same scheduled match. Submit in tab 1 (succeeds). Submit in tab 2 with different values → conflict page renders. Try each of Keep mine / Use theirs / Let me decide.
5. On mobile viewport (Chrome devtools), the two score panels stack and `+`/`−` buttons are touch-sized.

If all five pass, mark the issue ready for review.

- [ ] **Step 4: Final commit if any fixups were needed**

If any ruff / formatting fixes came out of Step 2, they land as a final commit:

```bash
git commit -F - <<'EOF'
chore(soccer): #27 lint/format fixups

Auto-fixes surfaced by ruff after the feature branch landed.
EOF
```

---

## Self-review checklist

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| §3.1 Dashboard stopgap + code-jump + recent list | 12 |
| §3.2 GET form + terminal template | 3 |
| §3.3 Happy POST + CAS + placeholder propagation | 5 |
| §3.4 409 render + hidden user_* fields + banner | 7 |
| §3.5 keep_mine / use_theirs / manual dispatch | 8 |
| §5 File layout | 1, 3, 7, 10, 12 |
| §6 Form fields + clean() rules | 1, 2 |
| §7.1 match_edit template | 3 |
| §7.2 match_edit_conflict template | 7 |
| §7.3 match_edit_terminal template | 3 |
| §8.1 GET tests | 3 |
| §8.2 Happy tests (completed/forfeit/cancel/placeholder) | 5 |
| §8.3 Validation / state-machine tests | 6 |
| §8.4 Conflict tests (409/keep_mine/use_theirs/manual) | 7, 8 |
| §8.5 Dashboard stopgap tests | 12 |
| §9 Concurrency (atomic CAS + placeholder inside transaction) | 5, 9 |
| §10 Non-goals (no HTMX, no points override UI, no withdrawn_forfeit in dropdown) | 1 (choices filter), 5 (no HTMX) |

**Placeholder scan:** Every code step contains complete, runnable content — no "TODO", "implement later", or "similar to Task N".

**Type consistency:**
- `_auto_points(hg, ag, tournament)` defined in Task 5, used only in Task 5.
- `TERMINAL_STATUSES` defined in Task 3, referenced in Task 5 (same file).
- `resolve_downstream_placeholders` imported once in Task 5, reused in Task 8.
- Form field names consistent across tasks: `version`, `status`, `home_goals`, `away_goals`, `forfeit_side`, `comment`.
- Hidden-input names consistent across Task 7 (template) and Task 8 (view reader): `user_status`, `user_home_goals`, `user_away_goals`, `user_forfeit_side`, `user_comment`.
- `_render_conflict(request, match, user_submission)` signature matches between Task 7 (definition) and Task 8 (call from `_handle_keep_mine`).
