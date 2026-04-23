# First-stage fixture generation UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a host-facing confirm-and-generate UI for initial
fixture generation across round-robin / Swiss round 1 / single-elim,
wrap the three per-type generators in a single dispatcher, surface
post-success counts on the league detail, and extend unfreeze so the
regeneration flow works end to end.

**Architecture:** One view in `core/fixture_generation_views.py`
(host-only, GET + POST on the same URL) calling a new
`soccer.fixtures.generate_fixtures(stage, actor=...)` dispatcher that
routes by `stage.stage_type`. The view builds a `_FixtureGenPlan`
view-model with per-stage-type preconditions and predicted match/round
counts; on POST it re-renders the confirm page on
`FixtureGenerationError` and redirects to entries on success. A
destructive extension of `StageUnfreezeView` deletes `Match` +
`StageRound` rows so the generators can run again after an unfreeze.

**Tech Stack:** Django 6.0 class-based views, `HostRequiredMixin` +
`_StageScopedMixin`, factory-boy + pytest-django, `transaction.atomic`
already supplied by the per-type generators, `django.contrib.messages`.

**Spec:** `docs/superpowers/specs/2026-04-24-fixture-generation-ui-design.md`

---

## File Structure

**Created:**

- `soccer/fixtures/__init__.py` — **modified**: add `generate_fixtures` dispatcher + export
- `core/fixture_generation_views.py` — view class + `_FixtureGenPlan` + precondition helpers
- `templates/stage/generate_fixtures_confirm.html` — GET/POST confirm page
- `core/tests/test_fixture_generation_views.py` — view + permission tests
- `soccer/tests/test_fixtures_dispatcher.py` — dispatcher unit tests

**Modified:**

- `core/tournament_urls.py` — register two URL names for the same path
- `templates/stage_entry/list.html` — add "Generate fixtures" CTA
- `templates/league/detail.html` — show match + round counts next to ❄ pill
- `core/league_views.py` — compute `stage.fixture_summary` per stage
- `core/stage_entry_views.py` — extend `StageUnfreezeView.post()` to delete Match + StageRound
- `templates/stage_entry/unfreeze_confirm.html` — updated destructive copy
- `core/tests/test_stage_entry_views.py` — extend unfreeze tests

---

## Task 1: Dispatcher — `soccer.fixtures.generate_fixtures`

**Files:**

- Create: `soccer/tests/test_fixtures_dispatcher.py`
- Modify: `soccer/fixtures/__init__.py`

---

- [ ] **Step 1: Write the failing test — RR dispatch**

Create `soccer/tests/test_fixtures_dispatcher.py`:

```python
"""Dispatcher tests for soccer.fixtures.generate_fixtures.

The dispatcher picks the right per-type generator by stage.stage_type.
Each happy-path branch is covered by a minimal end-to-end generate
(matches persist, freeze is set) so a regression in the dispatcher's
wiring surfaces clearly in this file — not diluted across the per-
generator test suites.
"""

import pytest

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def test_dispatches_round_robin():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert Match.objects.filter(stage=stage).count() == 6  # C(4,2)
    assert isinstance(result, list)
    assert len(result) == 6
```

- [ ] **Step 2: Run the test — expect ImportError (no `generate_fixtures` yet)**

```bash
uv run pytest soccer/tests/test_fixtures_dispatcher.py::test_dispatches_round_robin -x
```

Expected: `ImportError: cannot import name 'generate_fixtures' from 'soccer.fixtures'`.

- [ ] **Step 3: Add the dispatcher**

Modify `soccer/fixtures/__init__.py`:

```python
"""Fixture generators — soccer.

Public surface:

- ``generate_fixtures`` — type-dispatcher (spec §7, issue #53)
- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``generate_single_elim`` (spec §7.3, issue #23)
- ``resolve_downstream_placeholders`` (spec §10.5, issue #24)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import generate_single_elim
from soccer.fixtures.swiss import generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)


def generate_fixtures(stage, *, actor=None):
    """Dispatch to the correct per-type generator for ``stage``.

    Returns the per-type generator's native return value —
    ``list[Match]`` for RR and SE, ``StageRound`` for Swiss. Callers
    that need a homogeneous count must branch on the return type
    themselves (see ``core.fixture_generation_views._summarise``).

    Raises ``FixtureGenerationError`` for an unrecognised
    ``stage.stage_type`` so a corrupted row surfaces loudly rather
    than silently doing nothing. The per-type generators each raise
    the same error class for their own guard failures, so callers
    need to catch only one exception type.
    """
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return generate_round_robin(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return generate_swiss_round(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return generate_single_elim(stage, actor=actor)
    raise FixtureGenerationError(
        f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
    )


__all__ = [
    "FixtureGenerationError",
    "generate_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "resolve_downstream_placeholders",
]
```

- [ ] **Step 4: Run the test — expect PASS**

```bash
uv run pytest soccer/tests/test_fixtures_dispatcher.py::test_dispatches_round_robin -x
```

- [ ] **Step 5: Add SE + Swiss dispatch tests + unsupported-type test**

Append to `soccer/tests/test_fixtures_dispatcher.py`:

```python
from core.models import StageRound


def test_dispatches_single_elim():
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert isinstance(result, list)
    # 2 SF + 1 F (bronze only if tournament.has_third_place_match).
    assert Match.objects.filter(stage=stage).count() >= 3


def test_dispatches_swiss_round_1():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert isinstance(result, StageRound)
    assert result.index == 1
    assert Match.objects.filter(stage=stage).count() == 2


def test_rejects_unsupported_stage_type():
    stage = StageFactory(stage_type="not_a_real_type")

    with pytest.raises(FixtureGenerationError, match="unsupported stage_type"):
        generate_fixtures(stage)
```

- [ ] **Step 6: Run the full dispatcher test file — expect all PASS**

```bash
uv run pytest soccer/tests/test_fixtures_dispatcher.py -v
```

- [ ] **Step 7: Confirm per-type generator tests still pass (no regressions)**

```bash
uv run pytest soccer/tests/test_round_robin_fixtures.py soccer/tests/test_swiss_fixtures.py soccer/tests/test_fixtures_single_elim.py -q
```

Expected: all green.

- [ ] **Step 8: Confirm the advance-views path still passes (the `generate_single_elim` call site)**

```bash
uv run pytest soccer/tests/test_advance_stage.py -q
```

Expected: all green.

- [ ] **Step 9: Commit**

```bash
git add soccer/fixtures/__init__.py soccer/tests/test_fixtures_dispatcher.py
git commit -F - <<'EOF'
feat(soccer): #53 add generate_fixtures dispatcher

Previously callers wanting to generate fixtures had to know the stage
type and import the matching per-type generator. This commit adds a
single `generate_fixtures(stage, *, actor)` entry point that routes
by `stage.stage_type`, so the upcoming #53 host view can call one
function regardless of stage type.

- Add `generate_fixtures` to `soccer/fixtures/__init__.py` + __all__
- Keep `generate_round_robin`/`generate_swiss_round`/
  `generate_single_elim` public — advance_views keeps the typed call
- Unsupported stage_type raises FixtureGenerationError so a corrupt
  row surfaces loudly
- New `soccer/tests/test_fixtures_dispatcher.py` covers all three
  happy paths end-to-end plus the unsupported-type guard
EOF
```

---

## Task 2: View scaffold + URL + permissions matrix

**Files:**

- Create: `core/fixture_generation_views.py`
- Create: `templates/stage/generate_fixtures_confirm.html`
- Modify: `core/tournament_urls.py`
- Create: `core/tests/test_fixture_generation_views.py`

---

- [ ] **Step 1: Write the failing test — URL resolves and GET 200 for host**

Create `core/tests/test_fixture_generation_views.py`:

```python
"""Tests for StageGenerateFixturesView (#53).

See docs/superpowers/specs/2026-04-24-fixture-generation-ui-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _rr_stage_with_entries(n=4):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(n):
        StageEntryFactory(stage=stage)
    return t, stage


class TestGetConfirmPage:
    def test_host_gets_200(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 200
```

- [ ] **Step 2: Run the test — expect NoReverseMatch (URL not registered)**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestGetConfirmPage::test_host_gets_200 -x
```

Expected: `NoReverseMatch: Reverse for 'stage_generate_fixtures_confirm' not found.`

- [ ] **Step 3: Create the view module (minimum viable)**

Create `core/fixture_generation_views.py`:

```python
"""Host-facing fixture generation UI (#53).

One view, GET + POST on the same URL. GET renders a confirm page
with a per-stage-type precondition plan; POST dispatches through
``soccer.fixtures.generate_fixtures`` and either redirects to the
entries page or re-renders the confirm page with an inline error.

Precondition logic for each stage type lives in `_build_plan`; the
view is deliberately thin so the precondition rules are unit-testable
without a full HTTP round-trip.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry, StageRound
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)

_FAIL = "fail"
_WARN = "warn"
_OK = "ok"


class _Precondition(NamedTuple):
    label: str
    status: str  # _OK | _WARN | _FAIL
    detail: str


@dataclass
class _FixtureGenPlan:
    stage_type_display: str
    generator_name: str
    active_entry_count: int
    predicted_match_count: int
    predicted_round_count: int | None
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_generate(self) -> bool:
        if self.active_entry_count == 0:
            return False
        return all(p.status != _FAIL for p in self.preconditions)


def _build_plan(stage) -> _FixtureGenPlan:
    """Compute the view-model. Pure read; no DB writes."""
    # Filled in across Tasks 3-5. For Task 2 this is a placeholder that
    # returns a minimally-valid plan so the scaffold's GET renders.
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name="",
        active_entry_count=active,
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[],
    )


def _summarise(result) -> int:
    """Return the number of Match rows produced by a generator result.

    ``list[Match]`` → ``len(result)``. ``StageRound`` →
    ``result.matches.count()`` (includes the bye row if any).
    """
    if isinstance(result, StageRound):
        return result.matches.count()
    return len(result)


def _first_message(exc: FixtureGenerationError) -> str:
    msgs = getattr(exc, "messages", None)
    if msgs:
        return msgs[0]
    return str(exc)


class StageGenerateFixturesView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs the generator.

    Host-only (`HostRequiredMixin`). Editors 403, viewers/anon 404 via
    visibility-first mixin. PUT/PATCH/DELETE/TRACE are stripped so a
    CSRF'd PUT can't bypass later precondition checks — mirrors the
    shape of other mutating stage views.
    """

    template_name = "stage/generate_fixtures_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = generate_fixtures(stage, actor=request.user)
        except FixtureGenerationError as exc:
            ctx = self._context()
            ctx["error_message"] = _first_message(exc)
            return render(request, self.template_name, ctx)
        match_count = _summarise(result)
        messages.success(
            request,
            f"Generated {match_count} match{pluralize(match_count, 'es')}. "
            f"Next: auto-place the schedule (coming soon).",
        )
        return redirect(
            "tournament:entry_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )
```

- [ ] **Step 4: Register the URL (two names, same path)**

Modify `core/tournament_urls.py`. Add the import at the top of the `from core import …` block:

```python
from core import (
    auto_seed_views,
    fixture_generation_views,  # add this line, alphabetical
    …
)
```

Then add these two `path(...)` entries inside `urlpatterns`, placed near the other stage-scoped routes (next to `stage_unfreeze`):

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/fixtures/new/",
    fixture_generation_views.StageGenerateFixturesView.as_view(),
    name="stage_generate_fixtures_confirm",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/fixtures/new/",
    fixture_generation_views.StageGenerateFixturesView.as_view(),
    name="stage_generate_fixtures",
),
```

- [ ] **Step 5: Create the minimum-viable template so GET renders**

Create `templates/stage/generate_fixtures_confirm.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">{{ stage.name }}</a>
  <span class="sep">/</span>
  <span class="cur">Generate fixtures</span>
{% endblock %}

{% block tournament_heading %}
  Generate fixtures — {{ stage.name }}
{% endblock %}

{% block tournament_content %}
  {% if error_message %}
    <div class="alert alert-danger" role="alert" style="margin:0 28px 14px">
      <strong>Generation failed.</strong> {{ error_message }}
    </div>
  {% endif %}

  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Summary</div>
    </div>
    <dl class="summary-dl" style="padding:12px 18px">
      <dt>Stage type</dt>
      <dd>{{ plan.stage_type_display }}</dd>
      <dt>Generator</dt>
      <dd class="mono" style="color:var(--mute)">{{ plan.generator_name|default:"—" }}</dd>
      <dt>Active entries</dt>
      <dd>{{ plan.active_entry_count }}</dd>
      <dt>Predicted</dt>
      <dd>
        {{ plan.predicted_match_count }} match{{ plan.predicted_match_count|pluralize:"es" }}
        {% if plan.predicted_round_count %}
          · {{ plan.predicted_round_count }} round{{ plan.predicted_round_count|pluralize }}
        {% endif %}
      </dd>
    </dl>
  </div>

  <div class="alert alert-warning" role="alert" style="margin:0 28px 14px">
    <strong>This will freeze the participant list.</strong>
    To change teams or seeds afterwards you'll need to unfreeze, which
    also deletes the matches.
  </div>

  {% if plan.preconditions %}
    <div class="panel">
      <div class="panel-head"><div class="panel-title">Preconditions</div></div>
      <table class="table table-sm table-borderless">
        <tbody>
          {% for p in plan.preconditions %}
            <tr>
              <td style="width:28px">
                {% if p.status == "ok" %}<span class="pill ok">✓</span>
                {% elif p.status == "warn" %}<span class="pill warn">⚠</span>
                {% else %}<span class="pill danger">✗</span>{% endif %}
              </td>
              <td>
                <strong>{{ p.label }}</strong>
                {% if p.detail %}<div class="muted">{{ p.detail }}</div>{% endif %}
              </td>
            </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  {% endif %}

  <form method="post"
        action="{% url 'tournament:stage_generate_fixtures' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}"
        style="margin:0 28px 14px">
    {% csrf_token %}
    <button type="submit" class="btn btn-primary"
            {% if not plan.can_generate %}disabled{% endif %}>Generate</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Cancel</a>
  </form>
{% endblock %}
```

- [ ] **Step 6: Run the host-200 test — expect PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestGetConfirmPage::test_host_gets_200 -x
```

- [ ] **Step 7: Add the full permission matrix (GET + POST)**

Append to `core/tests/test_fixture_generation_views.py`:

```python
class TestPermissionMatrix:
    def test_editor_get_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_get_404(self, client):
        # Private tournament; anon/unrelated user can't see it.
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_viewer_post_404(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())
        assert client.post(_post_url(stage)).status_code == 404

    def test_anon_get_redirects_to_login(self, client):
        t, stage = _rr_stage_with_entries()
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_post_redirects_to_login(self, client):
        t, stage = _rr_stage_with_entries()
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_put_not_allowed(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        assert client.put(_post_url(stage)).status_code == 405
```

- [ ] **Step 8: Run the permission matrix — expect all PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestPermissionMatrix -v
```

- [ ] **Step 9: Commit**

```bash
git add \
  core/fixture_generation_views.py \
  core/tournament_urls.py \
  core/tests/test_fixture_generation_views.py \
  templates/stage/generate_fixtures_confirm.html
git commit -F - <<'EOF'
feat(core): #53 scaffold StageGenerateFixturesView

Previously hosts had no UI to generate fixtures; this commit adds
the view, URL, and confirm template as a working skeleton. Per-
stage-type precondition logic lands in the next commits; this one
wires plumbing + permission gates so the rest is additive.

- New `core/fixture_generation_views.StageGenerateFixturesView`
  registered at `/t/.../stages/<pk>/fixtures/new/` under two URL
  names (confirm-link vs form-action), both host-only
- `_FixtureGenPlan` view-model + `_Precondition` NamedTuple live
  beside the view so rules stay unit-testable
- `_summarise` branches on `StageRound` vs `list[Match]` to return
  the match count for the success flash
- Minimal confirm template with summary card, warning alert,
  preconditions table, and disabled-gated submit button
- Permission matrix covered: host 200, editor 403, viewer 404,
  anon login-redirect, PUT 405
EOF
```

---

## Task 3: Round-robin preconditions + predicted counts

**Files:**

- Modify: `core/fixture_generation_views.py`
- Modify: `core/tests/test_fixture_generation_views.py`

---

- [ ] **Step 1: Write the failing test — RR happy-path plan**

Append to `core/tests/test_fixture_generation_views.py`:

```python
class TestBuildPlanRoundRobin:
    def test_happy_path_rr_single_leg(self, client):
        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.stage_type_display.lower().startswith("round")
        assert plan.generator_name == "generate_round_robin"
        assert plan.active_entry_count == 4
        # 4 teams, rr_legs=1, single group → C(4,2) = 6 matches.
        assert plan.predicted_match_count == 6
        # 4 teams, single group → n-1 = 3 rounds.
        assert plan.predicted_round_count == 3
        assert plan.can_generate is True
        # All preconditions should be ok (no warn/fail).
        assert all(p.status == "ok" for p in plan.preconditions)

    def test_rr_two_legs_doubles_count(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=2)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.predicted_match_count == 12  # 6 * 2
        assert plan.predicted_round_count == 6  # (n-1) * rr_legs
```

- [ ] **Step 2: Run — expect FAIL**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanRoundRobin -x
```

Expected: counts are 0 (the stub `_build_plan` returns zeros).

- [ ] **Step 3: Implement `_build_plan_rr`**

Add to `core/fixture_generation_views.py`, above `_build_plan`:

```python
from collections import Counter


_GENERATOR_NAMES = {
    STAGE_TYPE_ROUND_ROBIN: "generate_round_robin",
    STAGE_TYPE_SWISS: "generate_swiss_round",
    STAGE_TYPE_SINGLE_ELIM: "generate_single_elim",
}


def _active_group_sizes(stage) -> Counter:
    """Return {group_key -> count} of active StageEntry rows grouped by
    ``StageEntry.group``. Ungrouped entries use ``None`` as key — same
    convention as the round-robin generator."""
    sizes: Counter = Counter()
    for entry in stage.entries.filter(status=StageEntry.Status.ACTIVE).only("group"):
        sizes[entry.group] += 1
    return sizes


def _existing_match_count(stage) -> int:
    return Match.objects.filter(stage=stage).count()


def _build_plan_rr(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    group_sizes = _active_group_sizes(stage)
    active = sum(group_sizes.values())
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.rr_legs is None:
        preconditions.append(_Precondition(
            "rr_legs is set",
            _FAIL,
            "SoccerStageConfig.rr_legs is missing; edit the stage to set it.",
        ))
        rr_legs = None
    else:
        rr_legs = config.rr_legs
        preconditions.append(_Precondition(
            "rr_legs is set", _OK, f"rr_legs = {rr_legs}"
        ))

    if not group_sizes:
        preconditions.append(_Precondition(
            "At least one active entry", _FAIL, "Add teams to this stage first.",
        ))
    else:
        for group_key, n in sorted(
            group_sizes.items(),
            key=lambda kv: (kv[0] is not None, kv[0] or 0),
        ):
            label = f"Group {group_key}" if group_key is not None else "Ungrouped"
            if n == 0:
                preconditions.append(_Precondition(
                    label, _FAIL, "No active entries in this group.",
                ))
            elif n == 1:
                preconditions.append(_Precondition(
                    label, _WARN,
                    f"Only 1 entry; 0 matches will be generated for this group.",
                ))
            else:
                preconditions.append(_Precondition(
                    label, _OK, f"{n} entries",
                ))

    if existing_matches > 0:
        preconditions.append(_Precondition(
            "No existing matches", _FAIL,
            f"{existing_matches} match(es) already exist; unfreeze to regenerate.",
        ))
    else:
        preconditions.append(_Precondition(
            "No existing matches", _OK, "",
        ))

    # Predicted match count.
    if rr_legs is None:
        predicted_matches = 0
    else:
        predicted_matches = sum(
            rr_legs * n * (n - 1) // 2
            for n in group_sizes.values()
            if n >= 2
        )

    # Predicted round count — only when every group has the same size
    # (uneven groups make the "rounds" concept ill-defined).
    if rr_legs and group_sizes and len(set(group_sizes.values())) == 1:
        max_n = next(iter(group_sizes.values()))
        predicted_rounds: int | None = rr_legs * (max_n - 1) if max_n >= 2 else 0
    else:
        predicted_rounds = None

    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_ROUND_ROBIN],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )
```

Replace the placeholder `_build_plan`:

```python
def _build_plan(stage) -> _FixtureGenPlan:
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _build_plan_rr(stage)
    # SE and Swiss land in Tasks 4 + 5. Until then, fall back to a
    # minimal plan so unknown stage_types don't crash.
    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name="",
        active_entry_count=stage.entries.filter(status=StageEntry.Status.ACTIVE).count(),
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[],
    )
```

- [ ] **Step 4: Run RR plan tests — expect PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanRoundRobin -v
```

- [ ] **Step 5: Add RR failure + warning tests**

Append to `TestBuildPlanRoundRobin`:

```python
    def test_rr_missing_rr_legs_is_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        # Intentionally NO SoccerStageConfig.
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["rr_legs is set"] == "fail"

    def test_rr_group_of_1_is_warn_and_still_can_generate(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, group=1)
        StageEntryFactory(stage=stage, group=1)
        StageEntryFactory(stage=stage, group=2)  # solo
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # Warn row, but still OK overall — single-entry group contributes 0.
        assert plan.can_generate is True
        assert plan.predicted_match_count == 1
        # Uneven groups → round count elided.
        assert plan.predicted_round_count is None

    def test_rr_existing_matches_is_fail(self, client):
        from soccer.tests.factories import MatchFactory

        t, stage = _rr_stage_with_entries()
        MatchFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["No existing matches"] == "fail"
```

- [ ] **Step 6: Run — expect all PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanRoundRobin -v
```

- [ ] **Step 7: Commit**

```bash
git add core/fixture_generation_views.py core/tests/test_fixture_generation_views.py
git commit -F - <<'EOF'
feat(core): #53 RR preconditions + predicted counts

Adds `_build_plan_rr` covering the three round-robin checks the
confirm page surfaces: rr_legs presence, per-group active-entry
counts (fail/warn/ok), and no-existing-matches. Predicted match
count uses the closed-form sum of C(n,2)*rr_legs; predicted round
count is rr_legs * (n-1) only when all groups have equal size,
otherwise elided.

- Warn when a group has exactly 1 entry (0 matches contribution)
  — still lets the host generate; the solo group is skipped
- Fail on missing rr_legs, zero-entry groups, or pre-existing
  matches (matching the generator's _assert_no_existing_matches)
- Tests cover happy path (1-leg + 2-leg), warn state, and each
  fail state independently
EOF
```

---

## Task 4: Single-elim preconditions + predicted counts

**Files:**

- Modify: `core/fixture_generation_views.py`
- Modify: `core/tests/test_fixture_generation_views.py`

---

- [ ] **Step 1: Write the failing test — SE happy-path plan**

Append to `core/tests/test_fixture_generation_views.py`:

```python
class TestBuildPlanSingleElim:
    def _se_stage(self, *, bracket=4, n_teams=4, has_bronze=False):
        t = TournamentFactory(is_public=True, has_third_place_match=has_bronze)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket)
        for _ in range(n_teams):
            StageEntryFactory(stage=stage)
        return t, stage

    def test_happy_path_se_4_teams(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=4, has_bronze=False)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.generator_name == "generate_single_elim"
        assert plan.active_entry_count == 4
        # 4-team bracket, no bronze: 2 SF + 1 F = 3 matches; 2 rounds.
        assert plan.predicted_match_count == 3
        assert plan.predicted_round_count == 2
        assert plan.can_generate is True

    def test_bronze_adds_one_match_one_round(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=4, has_bronze=True)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # 2 SF + 1 F + 1 3RD = 4 matches; rounds includes the 3rd-place.
        assert plan.predicted_match_count == 4
        assert plan.predicted_round_count == 3

    def test_too_few_teams_is_fail(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=1)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["Active entries within bracket"] == "fail"

    def test_too_many_teams_is_fail(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=8)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False

    def test_missing_bracket_size_is_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        # Intentionally no SoccerStageConfig.
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["se_bracket_size is set"] == "fail"
```

- [ ] **Step 2: Run — expect FAIL (stub still returns 0s for SE)**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanSingleElim -x
```

- [ ] **Step 3: Implement `_build_plan_se`**

Add to `core/fixture_generation_views.py` (next to `_build_plan_rr`). Reuse the SE generator's pure planner for a drift-free predicted count:

```python
from soccer.fixtures.single_elim import _bracket_plan


def _build_plan_se(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.se_bracket_size is None:
        preconditions.append(_Precondition(
            "se_bracket_size is set", _FAIL,
            "SoccerStageConfig.se_bracket_size is missing; edit the stage to set it.",
        ))
        bracket_size = None
    else:
        bracket_size = config.se_bracket_size
        preconditions.append(_Precondition(
            "se_bracket_size is set", _OK, f"bracket = {bracket_size}",
        ))

    if bracket_size is None:
        team_range_ok = False
        preconditions.append(_Precondition(
            "Active entries within bracket", _FAIL,
            "Set bracket size first.",
        ))
    elif active == 0:
        team_range_ok = False
        preconditions.append(_Precondition(
            "Active entries within bracket", _FAIL,
            "No active entries; add teams first.",
        ))
    elif active == 1:
        team_range_ok = False
        preconditions.append(_Precondition(
            "Active entries within bracket", _FAIL,
            "Single-elim needs at least 2 teams.",
        ))
    elif active > bracket_size:
        team_range_ok = False
        preconditions.append(_Precondition(
            "Active entries within bracket", _FAIL,
            f"{active} teams exceed bracket size {bracket_size}; "
            f"widen the bracket or withdraw teams.",
        ))
    else:
        team_range_ok = True
        preconditions.append(_Precondition(
            "Active entries within bracket", _OK,
            f"{active} / {bracket_size}",
        ))

    if existing_matches > 0:
        preconditions.append(_Precondition(
            "No existing matches", _FAIL,
            f"{existing_matches} match(es) already exist; unfreeze to regenerate.",
        ))
    else:
        preconditions.append(_Precondition(
            "No existing matches", _OK, "",
        ))

    # Predicted match count: simulate the pure bracket planner.
    predicted_matches = 0
    predicted_rounds: int | None = None
    if bracket_size is not None and team_range_ok:
        has_bronze = stage.league.tournament.has_third_place_match
        specs = _bracket_plan(
            t=active,
            bracket_size=bracket_size,
            has_bronze=has_bronze,
            code_prefix="",
        )
        predicted_matches = len(specs)
        bronze_emitted = any(s.label == "3RD" for s in specs)
        predicted_rounds = int(math.log2(bracket_size)) + (1 if bronze_emitted else 0)

    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_SINGLE_ELIM],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )
```

Extend `_build_plan`:

```python
def _build_plan(stage) -> _FixtureGenPlan:
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _build_plan_rr(stage)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return _build_plan_se(stage)
    # Swiss lands in Task 5. Fallback unchanged.
    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name="",
        active_entry_count=stage.entries.filter(status=StageEntry.Status.ACTIVE).count(),
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[],
    )
```

- [ ] **Step 4: Run SE plan tests — expect PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanSingleElim -v
```

- [ ] **Step 5: Commit**

```bash
git add core/fixture_generation_views.py core/tests/test_fixture_generation_views.py
git commit -F - <<'EOF'
feat(core): #53 SE preconditions + predicted counts

Reuses the SE generator's pure `_bracket_plan` function in dry-run
mode (code_prefix="") to compute the predicted match count, so the
prediction stays in lockstep with the generator without a parallel
formula. Round count is log2(bracket_size) plus one when the bronze
match is emitted.

- Fail rows for missing se_bracket_size, t < 2, t > bracket_size,
  and pre-existing matches
- Bronze only emits when `tournament.has_third_place_match` and both
  SF slots are real matches; predicted rounds mirrors the emitted
  specs, not bracket_size alone
- Tests cover 4-team no-bronze, bronze-on, t=1, t>bracket, missing
  config, and reuse the happy-path factory
EOF
```

---

## Task 5: Swiss round-1 preconditions + predicted counts

**Files:**

- Modify: `core/fixture_generation_views.py`
- Modify: `core/tests/test_fixture_generation_views.py`

---

- [ ] **Step 1: Write the failing test — Swiss R1 happy path**

Append to `core/tests/test_fixture_generation_views.py`:

```python
class TestBuildPlanSwiss:
    def _swiss_stage(self, *, n=4, swiss_rounds=3):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=swiss_rounds)
        for _ in range(n):
            StageEntryFactory(stage=stage)
        return t, stage

    def test_happy_path_even_n(self, client):
        t, stage = self._swiss_stage(n=4)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.generator_name == "generate_swiss_round"
        assert plan.active_entry_count == 4
        assert plan.predicted_match_count == 2  # 4//2
        # R1-only action: exactly 1 round is produced by this POST.
        assert plan.predicted_round_count == 1
        assert plan.can_generate is True
        assert all(p.status in {"ok", "warn"} for p in plan.preconditions)

    def test_odd_n_warns_about_bye(self, client):
        t, stage = self._swiss_stage(n=5)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # Bye counted in the predicted count.
        assert plan.predicted_match_count == 3  # (5+1)//2
        assert plan.can_generate is True
        warns = [p for p in plan.preconditions if p.status == "warn"]
        assert any("bye" in p.detail.lower() for p in warns)

    def test_too_few_entries_fail(self, client):
        t, stage = self._swiss_stage(n=1)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False

    def test_existing_matches_is_fail_r1_only_gate(self, client):
        from soccer.tests.factories import MatchFactory

        t, stage = self._swiss_stage(n=4)
        MatchFactory(stage=stage)  # any pre-existing match blocks R1.
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["No existing matches (round 1 only)"] == "fail"

    def test_missing_swiss_rounds_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["swiss_rounds is set"] == "fail"
```

- [ ] **Step 2: Run — expect FAIL**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanSwiss -x
```

- [ ] **Step 3: Implement `_build_plan_swiss`**

Add to `core/fixture_generation_views.py`:

```python
def _build_plan_swiss(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.swiss_rounds is None:
        preconditions.append(_Precondition(
            "swiss_rounds is set", _FAIL,
            "SoccerStageConfig.swiss_rounds is missing; edit the stage to set it.",
        ))
        swiss_rounds = None
    else:
        swiss_rounds = config.swiss_rounds
        preconditions.append(_Precondition(
            "swiss_rounds is set", _OK,
            f"{swiss_rounds} rounds total (this action generates round 1).",
        ))

    if active < 2:
        preconditions.append(_Precondition(
            "At least 2 active entries", _FAIL,
            "Swiss needs 2+ active teams.",
        ))
    else:
        preconditions.append(_Precondition(
            "At least 2 active entries", _OK, f"{active} entries",
        ))
        if active % 2 == 1:
            preconditions.append(_Precondition(
                "Odd team count",
                _WARN,
                "One auto-bye will be created and auto-completed for this round.",
            ))

    if existing_matches > 0:
        preconditions.append(_Precondition(
            "No existing matches (round 1 only)", _FAIL,
            f"{existing_matches} match(es) exist; round-2+ generation is a "
            f"separate flow (tracked in a follow-up issue).",
        ))
    else:
        preconditions.append(_Precondition(
            "No existing matches (round 1 only)", _OK, "",
        ))

    predicted_matches = (active + 1) // 2 if active >= 2 else 0
    predicted_rounds = 1 if (active >= 2 and swiss_rounds) else None

    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display(),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_SWISS],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )
```

Complete `_build_plan`:

```python
def _build_plan(stage) -> _FixtureGenPlan:
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _build_plan_rr(stage)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return _build_plan_se(stage)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _build_plan_swiss(stage)
    # Defensive: unknown stage type (e.g. a rogue DB update). Fail
    # with a visible precondition rather than a 500.
    return _FixtureGenPlan(
        stage_type_display=stage.get_stage_type_display() or stage.stage_type,
        generator_name="",
        active_entry_count=0,
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[_Precondition(
            "Supported stage type", _FAIL,
            f"stage_type={stage.stage_type!r} is not recognised.",
        )],
    )
```

- [ ] **Step 4: Run Swiss plan tests — expect PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestBuildPlanSwiss -v
```

- [ ] **Step 5: Commit**

```bash
git add core/fixture_generation_views.py core/tests/test_fixture_generation_views.py
git commit -F - <<'EOF'
feat(core): #53 Swiss round-1 preconditions + predicted counts

Adds `_build_plan_swiss` gated to round 1 only — any pre-existing
Match row flips the "No existing matches" row to fail, with copy
pointing at the separate round-2+ follow-up issue. Odd team counts
warn that a bye will be auto-created; the predicted count counts
the bye.

- Fail rows for missing swiss_rounds, active < 2, and existing matches
- Warn row for odd-N bye creation
- Predicted match count = ceil(active / 2) (counts bye)
- Predicted round count = 1 (this action only generates round 1)
- Also adds a defensive fall-through in `_build_plan` so an unknown
  stage_type surfaces as a fail precondition rather than a 500
EOF
```

---

## Task 6: POST dispatch — happy path + inline-error re-render

**Files:**

- Modify: `core/tests/test_fixture_generation_views.py`

(View code is already in place from Task 2.)

---

- [ ] **Step 1: Write the happy-path tests (one per stage type)**

Append to `core/tests/test_fixture_generation_views.py`:

```python
class TestPostHappyPath:
    def test_post_rr_creates_matches_and_freezes(self, client):
        from core.models import StageEntry as _SE

        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert resp["Location"].endswith("/entries/")
        assert Match.objects.filter(stage=stage).count() == 6
        # All active entries frozen by the generator.
        assert stage.entries.filter(
            status=_SE.Status.ACTIVE, frozen_at__isnull=True,
        ).count() == 0

    def test_post_swiss_r1_creates_stage_round_and_matches(self, client):
        from core.models import StageRound

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert StageRound.objects.filter(stage=stage, index=1).exists()
        assert Match.objects.filter(stage=stage).count() == 2

    def test_post_se_creates_matches(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert Match.objects.filter(stage=stage).count() == 3

    def test_post_flashes_match_count(self, client):
        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage), follow=True)
        messages_list = [m.message for m in resp.context["messages"]]
        assert any("Generated 6 matches" in m for m in messages_list)
        assert any("auto-place" in m.lower() for m in messages_list)


class TestPostErrorRerender:
    def test_fixture_generation_error_rerenders_with_inline_message(
        self, client, monkeypatch,
    ):
        from core import fixture_generation_views

        t, stage = _rr_stage_with_entries(n=4)

        def _boom(stage, *, actor=None):
            raise FixtureGenerationError("boom: simulated failure")

        monkeypatch.setattr(fixture_generation_views, "generate_fixtures", _boom)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        assert resp.context["error_message"] == "boom: simulated failure"
        assert Match.objects.filter(stage=stage).count() == 0
        # Plan is still in context so the confirm page renders fully.
        assert resp.context["plan"] is not None


# Late import for the monkeypatch test so it doesn't leak above.
from soccer.fixtures import FixtureGenerationError  # noqa: E402
```

Note: the `from soccer.fixtures import FixtureGenerationError` at the
bottom of the file is intentional — the test file already imports it
via the monkeypatch, but keeping it at the bottom keeps the
"Test*" class block contiguous at the top.

- [ ] **Step 2: Run the new POST tests — expect all PASS**

```bash
uv run pytest core/tests/test_fixture_generation_views.py::TestPostHappyPath core/tests/test_fixture_generation_views.py::TestPostErrorRerender -v
```

- [ ] **Step 3: Run the full fixture-generation test file**

```bash
uv run pytest core/tests/test_fixture_generation_views.py -q
```

Expected: everything green.

- [ ] **Step 4: Regression check — advance flow untouched**

```bash
uv run pytest soccer/tests/test_advance_stage.py -q
```

Expected: green (no code change on this path, but the import graph
now touches the dispatcher — good to confirm).

- [ ] **Step 5: Commit**

```bash
git add core/tests/test_fixture_generation_views.py
git commit -F - <<'EOF'
test(core): #53 lock POST dispatch + error re-render

Covers the three happy-path branches end-to-end (RR / Swiss R1 / SE)
plus the FixtureGenerationError re-render path. The error test uses
monkeypatch on the view's `generate_fixtures` reference so it
exercises the `_first_message` + context-preserving re-render without
having to construct a real generator failure.

- RR POST creates 6 matches, freezes active entries, redirects
  to entries
- Swiss R1 POST creates StageRound index=1 + 2 matches
- SE POST creates 3 matches (no bronze)
- Success flash contains "Generated N matches" + auto-place hint
- FixtureGenerationError → 200, `error_message` in context,
  no matches persisted, plan still rendered
EOF
```

---

## Task 7: "Generate fixtures" CTA on the entries page

**Files:**

- Modify: `templates/stage_entry/list.html`
- Modify: `core/tests/test_stage_entry_views.py`

---

- [ ] **Step 1: Write the failing test — CTA visible for host, hidden otherwise**

Append to `core/tests/test_stage_entry_views.py` (find the end of the file; add after the last test class):

```python
class TestGenerateFixturesCTA:
    def test_host_sees_generate_fixtures_button_when_entries_exist(self, client):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert resp.status_code == 200
        url = reverse(
            "tournament:stage_generate_fixtures_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert url.encode() in resp.content
        # Copy assertion — the button label.
        assert b"Generate fixtures" in resp.content

    def test_cta_hidden_when_stage_frozen(self, client):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory
        from django.utils import timezone

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        # Freeze one entry to flip `is_frozen` on the list view.
        StageEntryFactory(stage=stage, frozen_at=timezone.now())
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content

    def test_cta_hidden_for_editor(self, client):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.EDITOR,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content

    def test_cta_hidden_when_no_entries(self, client):
        from core.tests.factories import LeagueFactory, StageFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        # No entries.
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content
```

If imports at the top of `test_stage_entry_views.py` don't already
include `STAGE_TYPE_SINGLE_ELIM` / `SoccerStageConfigFactory`, check
the file — the other unfreeze tests already pull them; reuse.

- [ ] **Step 2: Run — expect FAIL on the first test (button not in template yet)**

```bash
uv run pytest core/tests/test_stage_entry_views.py::TestGenerateFixturesCTA -v
```

Expected: first test fails (URL is not linked from the template).

- [ ] **Step 3: Add the CTA to `templates/stage_entry/list.html`**

Find the `{% block tournament_actions %}` block (line ~19). Add a
new link alongside the "+ Add team" button, gated on
`can_edit and not is_frozen and entries`:

```django
{% block tournament_actions %}
  {% if can_edit and not is_frozen %}
    <a class="btn btn-primary"
       href="{% url 'tournament:entry_create' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">+ Add team</a>
  {% endif %}
  {% if can_edit and not is_frozen and entries %}
    <a class="btn btn-primary"
       href="{% url 'tournament:stage_generate_fixtures_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
      Generate fixtures
    </a>
  {% endif %}
  {% if can_edit and is_frozen %}
    <a class="btn btn-outline-warning"
       href="{% url 'tournament:stage_unfreeze' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Unfreeze…</a>
  {% endif %}
{% endblock %}
```

- [ ] **Step 4: Run CTA tests — expect all PASS**

```bash
uv run pytest core/tests/test_stage_entry_views.py::TestGenerateFixturesCTA -v
```

- [ ] **Step 5: Commit**

```bash
git add templates/stage_entry/list.html core/tests/test_stage_entry_views.py
git commit -F - <<'EOF'
feat(core): #53 add Generate fixtures CTA on entries page

Adds the host-only "Generate fixtures" button to the entries list,
gated on `can_edit and not is_frozen and entries`. The button links
at the confirm URL; the view itself is HostRequiredMixin-gated so
editors and viewers hitting the URL directly still see 403 / 404 —
removing the button is a UX nicety, not a security gate.

- Button visible only for hosts with at least 1 entry and an
  unfrozen stage
- Tests cover the four hide/show cases (host+entries visible,
  frozen hidden, editor hidden, no-entries hidden)
EOF
```

---

## Task 8: League-detail post-success counts

**Files:**

- Modify: `core/league_views.py`
- Modify: `templates/league/detail.html`
- Create/modify: tests in `core/tests/test_league_views.py`

---

- [ ] **Step 1: Write the failing test — frozen stage shows "N matches"**

Open `core/tests/test_league_views.py` (find the existing class
structure) and add a test class. If the file doesn't exist, create
it with the following scaffold; if it exists, just append the class:

```python
class TestStageFixtureSummary:
    def test_se_stage_with_matches_shows_match_and_round_counts(self, client):
        """A frozen single-elim stage renders 'N matches · M rounds'
        next to the ❄ frozen pill on the league detail page.
        """
        from django.urls import reverse
        from django.utils import timezone

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_single_elim
        from soccer.models import STAGE_TYPE_SINGLE_ELIM
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_single_elim(stage)  # creates matches + freezes entries

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # 3 matches (2 SF + 1 F), 2 rounds.
        assert b"3 matches" in resp.content
        assert b"2 rounds" in resp.content

    def test_unfrozen_stage_shows_no_counts(self, client):
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        assert b"matches" not in resp.content.lower().split(b"stages")[-1][:2000] or \
               b"0 matches" not in resp.content
```

(The second test is a soft-check that the empty stage doesn't render
a count row; the main behavior is covered by the first test.)

- [ ] **Step 2: Run — expect FAIL**

```bash
uv run pytest core/tests/test_league_views.py::TestStageFixtureSummary -x
```

- [ ] **Step 3: Implement `_fixture_summary` and attach it per-stage**

Modify `core/league_views.py`. Add the helper below `_advance_state`'s
import block (near the top of the file, after other helpers):

```python
from dataclasses import dataclass


@dataclass
class _FixtureSummary:
    match_count: int
    round_count: int | None


def _fixture_summary(stage) -> _FixtureSummary | None:
    """Return a summary of generated fixtures for ``stage``, or None
    if no matches exist.

    Round count is stage-type-dependent:
    - Swiss: count distinct ``StageRound`` rows attached to the stage.
    - Single-elim: count distinct round-prefix labels on the stage's
      matches. ``F``, ``SF``, ``QF``, ``R{N}``, and ``3RD`` map to
      distinct rounds (bronze counts as its own round per the
      predicted-count formula).
    - Round-robin: rr_legs * (max_group_size - 1) when all active
      groups have equal size (post-freeze this equals the generated
      round count). None for uneven groups or when rr_legs is missing.
    """
    from soccer.models import (
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SINGLE_ELIM,
        STAGE_TYPE_SWISS,
        Match,
    )

    match_count = Match.objects.filter(stage=stage).count()
    if match_count == 0:
        return None

    round_count: int | None = None

    if stage.stage_type == STAGE_TYPE_SWISS:
        round_count = stage.stage_rounds.count()
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        labels = Match.objects.filter(stage=stage).values_list("code", flat=True)
        # Extract the suffix after the last ":" — matches the code
        # format produced by the SE generator (`{code_prefix}{label}`
        # where code_prefix ends in ":"). Unknown formats fall back
        # to None to avoid an incorrect row count.
        suffixes = set()
        for code in labels:
            if code and ":" in code:
                suffixes.add(code.rsplit(":", 1)[-1])
        if suffixes:
            buckets: set[str] = set()
            for s in suffixes:
                if s.startswith("QF"):
                    buckets.add("QF")
                elif s.startswith("SF"):
                    buckets.add("SF")
                elif s.startswith("R") and ":" not in s:
                    # "R16", "R32": treat each size as its own round.
                    buckets.add(s)
                else:
                    buckets.add(s)  # "F", "3RD"
            round_count = len(buckets)
    elif stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        config = getattr(stage, "soccer_config", None)
        if config is not None and config.rr_legs:
            # Derive per-group participant sizes from Match rows so the
            # count reflects what was actually generated, not the
            # current (possibly withdrawn-since) StageEntry list.
            group_teams: dict = {}
            for m in Match.objects.filter(stage=stage).only(
                "group", "home_team_id", "away_team_id"
            ):
                if m.home_team_id is None or m.away_team_id is None:
                    continue
                teams = group_teams.setdefault(m.group, set())
                teams.add(m.home_team_id)
                teams.add(m.away_team_id)
            sizes = {g: len(ts) for g, ts in group_teams.items()}
            if sizes and len(set(sizes.values())) == 1:
                n = next(iter(sizes.values()))
                if n >= 2:
                    round_count = config.rr_legs * (n - 1)

    return _FixtureSummary(match_count=match_count, round_count=round_count)
```

Attach it to each stage inside `LeagueDetailView.get_context_data`,
alongside the existing `advance_state` loop:

```python
stages = list(
    self.get_league()
    .stages.annotate(
        has_frozen_entries=Exists(
            StageEntry.objects.filter(stage=OuterRef("pk"), frozen_at__isnull=False)
        )
    )
    .order_by("order")
)
for stage in stages:
    stage.fixture_summary = _fixture_summary(stage)
    stage.advance_state = None
```

(Leave the rest of the method untouched — the existing
advance_state loop and `ctx` assembly stay as-is.)

- [ ] **Step 4: Render the summary in the template**

Modify `templates/league/detail.html`. Find the "Frozen" cell (around
line 84). Replace the inner block with:

```django
<td>
  {% if stage.has_frozen_entries %}
    <span class="pill warn" title="Fixtures have been generated">❄ frozen</span>
    {% if stage.fixture_summary %}
      <span class="mono" style="color:var(--mute);margin-left:6px">
        · {{ stage.fixture_summary.match_count }} match{{ stage.fixture_summary.match_count|pluralize:"es" }}{% if stage.fixture_summary.round_count %}
        · {{ stage.fixture_summary.round_count }} round{{ stage.fixture_summary.round_count|pluralize }}{% endif %}
      </span>
    {% endif %}
  {% else %}
    <span style="color:var(--dim)">—</span>
  {% endif %}
</td>
```

- [ ] **Step 5: Run the tests — expect PASS**

```bash
uv run pytest core/tests/test_league_views.py::TestStageFixtureSummary -v
```

- [ ] **Step 6: Commit**

```bash
git add core/league_views.py templates/league/detail.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): #53 show match + round counts on league detail

After fixture generation, the stage row on the league detail page
now shows "N matches · M rounds" next to the ❄ frozen pill. Round
count derivation is per-stage-type: Swiss counts StageRound rows;
single-elim buckets match labels (QF/SF/F/R16/.../3RD) into distinct
rounds; round-robin computes rr_legs * (max_group_size - 1) only
when all groups have equal size.

- `_fixture_summary(stage)` helper returns None when zero matches,
  so the summary row only renders post-generation
- Match count is authoritative from a DB count; round count is
  derivable from existing rows with no new columns
- Uneven-group RR renders "N matches" without the rounds suffix
  (correct behavior — rounds aren't cleanly defined there)
EOF
```

---

## Task 9: Extend `StageUnfreezeView` to delete Match + StageRound

**Files:**

- Modify: `core/stage_entry_views.py`
- Modify: `templates/stage_entry/unfreeze_confirm.html`
- Modify: `core/tests/test_stage_entry_views.py`

---

- [ ] **Step 1: Write the failing test — unfreeze deletes matches**

Append to `core/tests/test_stage_entry_views.py`:

```python
class TestUnfreezeDeletesMatches:
    def test_unfreeze_deletes_matches_and_stage_rounds(self, client):
        from core.models import StageRound
        from core.tests.factories import (
            LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory,
        )
        from soccer.fixtures import generate_swiss_round
        from soccer.models import Match, STAGE_TYPE_SWISS
        from soccer.tests.factories import SoccerStageConfigFactory
        from django.urls import reverse
        from django.utils import timezone

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_swiss_round(stage)
        assert Match.objects.filter(stage=stage).count() == 2
        assert StageRound.objects.filter(stage=stage).count() == 1

        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.post(url, follow=True)
        assert resp.status_code == 200
        # Matches deleted, StageRound rows deleted, frozen_at cleared.
        assert Match.objects.filter(stage=stage).count() == 0
        assert StageRound.objects.filter(stage=stage).count() == 0
        assert stage.entries.filter(frozen_at__isnull=False).count() == 0
        # Flash mentions both counts.
        msgs = [m.message for m in resp.context["messages"]]
        assert any("4" in m and "2 match" in m for m in msgs), msgs

    def test_unfreeze_with_zero_matches_still_clears_frozen_at(self, client):
        """Regression: frozen_at-only state (no matches) still unfreezes.
        This is the state between `freeze_active_entries` and Match
        creation in a theoretically-interrupted generation; the
        existing behavior must be preserved."""
        from core.tests.factories import (
            LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory,
        )
        from django.urls import reverse
        from django.utils import timezone

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type="round_robin")
        entry = StageEntryFactory(stage=stage, frozen_at=timezone.now())

        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.post(url, follow=True)
        entry.refresh_from_db()
        assert entry.frozen_at is None

    def test_unfreeze_confirm_page_shows_match_count(self, client):
        from core.tests.factories import (
            LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory,
        )
        from soccer.fixtures import generate_round_robin
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory
        from django.urls import reverse

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)

        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=t, role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert b"6 match" in resp.content
```

- [ ] **Step 2: Run — expect FAIL (matches survive unfreeze today)**

```bash
uv run pytest core/tests/test_stage_entry_views.py::TestUnfreezeDeletesMatches -v
```

- [ ] **Step 3: Extend `StageUnfreezeView`**

Modify `core/stage_entry_views.py`. Find `StageUnfreezeView._context`
and `.post`:

Replace `_context`:

```python
    def _context(self):
        stage = self.get_stage()
        from soccer.models import Match
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "frozen_count": stage.entries.filter(frozen_at__isnull=False).count(),
            "match_count": Match.objects.filter(stage=stage).count(),
        }
```

Replace `post`:

```python
    def post(self, request, *args, **kwargs):
        from core.models import StageRound
        from soccer.models import Match

        stage = self.get_stage()
        count = 0
        match_count = 0
        with transaction.atomic():
            _lock_stage_for_write(stage)
            match_count = Match.objects.filter(stage=stage).count()
            # Delete Match rows first; Match has the FK to StageRound,
            # so StageRound won't cascade from Match deletion — we
            # clean them up explicitly afterwards.
            Match.objects.filter(stage=stage).delete()
            StageRound.objects.filter(stage=stage).delete()
            entries = list(
                stage.entries.select_for_update().filter(frozen_at__isnull=False)
            )
            for entry in entries:
                entry.frozen_at = None
                entry.save(update_fields=["frozen_at"])
                count += 1

        if count == 0 and match_count == 0:
            messages.info(request, "Nothing to unfreeze on this stage.")
        elif match_count == 0:
            messages.success(
                request,
                f"Unfroze {count} entry/entries. Regenerate fixtures from Entries.",
            )
        else:
            messages.success(
                request,
                f"Unfroze {count} entry/entries and removed {match_count} "
                f"match{'es' if match_count != 1 else ''}. "
                f"Regenerate fixtures from Entries.",
            )
        return _list_redirect(self)
```

- [ ] **Step 4: Update the confirm template**

Modify `templates/stage_entry/unfreeze_confirm.html`. Replace the
`<ul>` contents and update the heading warning:

```django
<div class="alert alert-warning">
  <strong>This is a destructive action.</strong>
  <p class="mb-2 mt-2">
    Unfreezing resets this stage to its pre-generation state so you
    can edit entries and regenerate fixtures.
  </p>
  <ul class="mb-0">
    <li>{{ frozen_count }} entry/entries currently frozen.</li>
    <li>
      {% if match_count %}
        <strong>{{ match_count }} match{{ match_count|pluralize:"es" }} will be deleted</strong>,
        including any results entered on them.
      {% else %}
        No matches to remove.
      {% endif %}
    </li>
    <li>The action is audit-logged ({{ request.user.email }}).</li>
  </ul>
</div>
```

Also update the submit button label to reflect the stronger action:

```django
<button type="submit" class="btn btn-warning">
  Yes, unfreeze {{ stage.name }}{% if match_count %} and delete {{ match_count }} match{{ match_count|pluralize:"es" }}{% endif %}
</button>
```

- [ ] **Step 5: Run unfreeze tests — expect all PASS**

```bash
uv run pytest core/tests/test_stage_entry_views.py::TestUnfreezeDeletesMatches -v
```

- [ ] **Step 6: Run the pre-existing unfreeze tests — expect still PASS**

The existing file has unfreeze tests further up; re-run everything
related:

```bash
uv run pytest core/tests/test_stage_entry_views.py -k unfreeze -v
```

Expected: all green. If any test pinned the old "stays in place"
copy, update its assertion — the spec says unfreeze now deletes
matches, so the old copy is incorrect.

- [ ] **Step 7: Commit**

```bash
git add \
  core/stage_entry_views.py \
  templates/stage_entry/unfreeze_confirm.html \
  core/tests/test_stage_entry_views.py
git commit -F - <<'EOF'
feat(core): #53 unfreeze now deletes matches + StageRound rows

Previously unfreeze was a benign flag-flip — it cleared frozen_at on
entries but left Match rows intact, leaving the stage in an
inconsistent half-state: entries editable, matches still referencing
them, and the generator refusing to regenerate because matches
existed. This commit makes unfreeze a full reset to the pre-
generation state.

- `StageUnfreezeView.post` deletes Match rows and StageRound rows
  (Match→StageRound FK direction means Match deletion does NOT
  cascade; explicit StageRound cleanup required)
- All deletions happen inside the existing per-stage write lock so
  a racing fixture regeneration sees either the pre- or post-
  unfreeze state, never a torn one
- Flash copy spells out both counts: "Unfroze N entries and removed
  M matches. Regenerate fixtures from Entries."
- Confirm template + submit button now spell out the match count
  that will be deleted, so the destruction is explicit before the
  click
- Match results on any played matches ARE destroyed. Hosts wanting
  to edit a single result keep Match reopen (#52) as the non-
  destructive option
EOF
```

---

## Task 10: Final sweep + regression guardrails

**Files:**

- (read-only check across the repo)

---

- [ ] **Step 1: Run the full test suite**

```bash
uv run pytest -q
```

Expected: all green. If any test is red, check whether it's pinned to
old unfreeze copy (update it), old advance test (unlikely), or a
genuine regression (investigate before continuing).

- [ ] **Step 2: Run the specific files this PR touches**

```bash
uv run pytest \
  soccer/tests/test_fixtures_dispatcher.py \
  core/tests/test_fixture_generation_views.py \
  core/tests/test_stage_entry_views.py \
  core/tests/test_league_views.py \
  soccer/tests/test_advance_stage.py \
  soccer/tests/test_round_robin_fixtures.py \
  soccer/tests/test_swiss_fixtures.py \
  soccer/tests/test_fixtures_single_elim.py \
  -v
```

Expected: all green.

- [ ] **Step 3: Lint + format**

```bash
uv run ruff check .
uv run ruff format --check .
```

Expected: no issues. If formatting says "would reformat", run
`uv run ruff format .` and amend the relevant commit locally before
pushing.

- [ ] **Step 4: Smoke-test the UI manually**

If you have Docker/compose set up:

```bash
docker compose up -d
# Log in as a host, create a tournament + league + stage + entries,
# visit the entries page, click "Generate fixtures", run through
# the confirm page, and confirm:
#  1. The plan shows the expected counts per stage type
#  2. Generate creates matches + redirects to entries
#  3. The success flash mentions the count
#  4. The league detail shows "N matches · M rounds" next to ❄
#  5. Clicking Unfreeze shows the match count in the confirm page
#  6. Unfreeze deletes matches and clears frozen_at
```

If Docker isn't available, run `uv run python manage.py runserver` and
exercise the same paths.

- [ ] **Step 5: Final commit — none needed if all green**

No code changes in this step; if the suite is green, the work is
complete. Push the branch and open the PR.

---

## Self-review notes

Pass 1 — spec coverage:

- §3.1 file map → Tasks 1, 2, 8, 9 cover each row.
- §4 URL + routing → Task 2 step 4.
- §5 dispatcher → Task 1.
- §6 view → Task 2 (scaffold) + Task 6 (POST path).
- §7 plan fields + §7.1 per-type rules → Tasks 3, 4, 5.
- §8 template → Task 2 step 5 (structure) + rendered via plan from
  Tasks 3–5. Error banner → Task 6 test asserts context; template
  already has the block from Task 2.
- §9 CTA → Task 7.
- §10 league-detail counts → Task 8.
- §11 unfreeze extension → Task 9.
- §12 permission matrix → Task 2 step 7.
- §13 tests → spread across Tasks 1–9 as per-task TDD plus Task 10
  full-suite check.
- §15 risks: `_bracket_plan` dry-run reuse in Task 4 (side-effect-
  free path confirmed pre-plan); RR formula pinned by Task 3's
  multi-input tests; unfreeze blast radius hardened by Task 9's
  confirm-page copy.

Pass 2 — placeholder scan: no TBD / TODO / "handle edge cases" in any
task body. Every code block is complete.

Pass 3 — type/name consistency:

- `_FixtureGenPlan`, `_Precondition`, `_build_plan`, `_build_plan_rr`,
  `_build_plan_se`, `_build_plan_swiss` — same names Task 2 through 5.
- `_summarise` signature `(result) -> int` consistent in Task 2 and
  Task 6 tests.
- `_fixture_summary` in Task 8 is a different helper (lives in
  `league_views.py`); name prefix `_fixture_` not colliding with the
  view's `_FixtureGenPlan`.
- `generate_fixtures(stage, *, actor=None)` signature identical in
  Task 1 dispatcher and Task 2 view call site.
- URL names `stage_generate_fixtures_confirm` vs
  `stage_generate_fixtures` consistent across view, URL registration,
  tests, and templates.
