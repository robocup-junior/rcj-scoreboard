# Host League Standings View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a host-accessible standings page at `/t/<slug>/leagues/<abbrev>/stages/<pk>/standings/` that consumes `StageRunState` from `soccer.run_state` (issue #48) and renders a ranked table with cut-line marking, tiebreak badges, and a stage selector — satisfying issue #47.

**Architecture:** Two new Django `TemplateView`s in a fresh `soccer/standings_views.py`, both mounted with `PublicOrMemberMixin` so public tournaments resolve for anonymous users but private tournaments 404 for non-members. A leaf-level `LeagueStandingsRedirectView` uses `run_state.current_stage_for_league(league)` to pick the default stage and issues a 302; the per-stage `StageStandingsView` renders the actual table. Templates split into a reusable `_table.html` partial (one ranked group) composed by a host-chrome `host.html` — the partial is designed to be consumable by #30 public views later without edits.

**Tech Stack:** Django 6 class-based views, Django templates, `soccer.run_state.get_stage_run_state`, pytest-django + factory-boy. No new dependencies.

**Issue:** [#47](https://github.com/robocup-junior/rcj-scoreboard/issues/47)

**Depends on:** #48 (merged, `soccer.run_state` available).

---

## File Structure

- Create: `soccer/standings_views.py` — two `TemplateView` classes: `LeagueStandingsRedirectView`, `StageStandingsView`.
- Modify: `soccer/urls.py` — add two URL patterns under the `leagues/<abbrev>/...` grammar.
- Create: `templates/soccer/standings/host.html` — host-chrome page extending `tournament/_base_tournament.html`.
- Create: `templates/soccer/standings/_table.html` — pure-rendering partial for one ranked group.
- Modify: `templates/league/detail.html` — add a "Standings" button to the per-stage action column (optional per-stage link) and one top-level "Standings" button for the league default.
- Create: `soccer/tests/test_standings_views.py` — view tests.

No changes to `soccer/run_state.py`, `soccer/models.py`, `core/models.py`, or any migrations.

Public URL surface (namespace `soccer:`):

- `soccer:league_standings` → `/t/<slug>/leagues/<abbrev>/standings/`
- `soccer:stage_standings` → `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/standings/`

---

## Task 1: URL patterns + stub views + 404/200 smoke tests

Wire the two URL patterns, stub both views so they render an empty `host.html`, and prove permissions work end-to-end (public tournament 200, private tournament 404 for anonymous).

**Files:**

- Create: `soccer/standings_views.py`
- Modify: `soccer/urls.py`
- Create: `templates/soccer/standings/host.html`
- Create: `templates/soccer/standings/_table.html`
- Create: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write the failing smoke tests**

Create `soccer/tests/test_standings_views.py`:

```python
"""Tests for host league standings view (#47)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
)


@pytest.mark.django_db
class TestStandingsUrls:
    """Both URLs reverse and route to a reachable view."""

    def test_league_leaf_url_resolves(self):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        url = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        assert url == f"/t/{t.slug}/leagues/{lg.abbrev}/standings/"

    def test_stage_url_resolves(self):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        assert url == f"/t/{t.slug}/leagues/{lg.abbrev}/stages/{stage.pk}/standings/"


@pytest.mark.django_db
class TestStandingsPermissions:
    """Visibility gate: private tournaments 404 for non-members."""

    def test_public_tournament_anon_gets_200(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200

    def test_private_tournament_anon_gets_404(self, client):
        t = TournamentFactory(is_public=False)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 404

    def test_nonexistent_tournament_gets_404(self, client):
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": "does-not-exist", "abbrev": "XXX", "pk": 1},
        )
        resp = client.get(url)
        assert resp.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: `NoReverseMatch: Reverse for 'league_standings' not found`.

- [ ] **Step 3: Create the stub views**

Create `soccer/standings_views.py`:

```python
"""Host-facing league standings view (#47).

Two entry points:

- ``LeagueStandingsRedirectView`` at ``/leagues/<abbrev>/standings/`` —
  picks the current stage via ``run_state.current_stage_for_league``
  and redirects to the per-stage URL; renders an explicit empty state
  when the league has no reviewable stages yet.
- ``StageStandingsView`` at ``/leagues/<abbrev>/stages/<pk>/standings/`` —
  renders the ranked table for that stage using ``StageRunState``.

Both views are gated by ``PublicOrMemberMixin``: public tournaments
resolve for anonymous users, private tournaments 404 for non-members.
The template partial ``soccer/standings/_table.html`` is structured
for reuse by the public views landing in #30 later — no coupling
required, but no coupling prevented either.
"""

from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin, _StageScopedMixin


class LeagueStandingsRedirectView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """Leaf URL: pick a default stage and redirect, else empty state.

    Task 2 implements the redirect + empty-state logic. Task 1
    leaves the view as a minimal 200 so permissions plumbing can be
    tested independently.
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = None
        ctx["run_state"] = None
        return ctx


class StageStandingsView(PublicOrMemberMixin, _StageScopedMixin, TemplateView):
    """Per-stage standings page. Consumes ``StageRunState`` in Task 3.

    Task 1 provides the minimum required to satisfy permissions
    tests: resolves stage + league, renders the empty host template.
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        ctx["run_state"] = None
        return ctx
```

- [ ] **Step 4: Wire URLs**

Modify `soccer/urls.py` — add two new `path(...)` entries under the existing `urlpatterns` list. The two new patterns go after the existing `match_reopen` pattern:

```python
from django.urls import path

from soccer import standings_views, views

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<str:code>/edit/",
        views.MatchEditView.as_view(),
        name="match_edit",
    ),
    path(
        "enter-result/",
        views.DashboardJumpToMatchView.as_view(),
        name="dashboard_jump_to_match",
    ),
    path(
        "matches/enter/",
        views.MatchResultsEntryView.as_view(),
        name="results_entry",
    ),
    path(
        "matches/<str:code>/result.json",
        views.MatchResultJSONView.as_view(),
        name="match_result_json",
    ),
    path(
        "matches/<str:code>/reopen/confirm/",
        views.MatchReopenView.as_view(),
        name="match_reopen_confirm",
    ),
    path(
        "matches/<str:code>/reopen/",
        views.MatchReopenView.as_view(),
        name="match_reopen",
    ),
    path(
        "leagues/<str:abbrev>/standings/",
        standings_views.LeagueStandingsRedirectView.as_view(),
        name="league_standings",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/standings/",
        standings_views.StageStandingsView.as_view(),
        name="stage_standings",
    ),
]
```

- [ ] **Step 5: Create the host template and partial**

Create `templates/soccer/standings/host.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <span class="cur">Standings</span>
{% endblock %}

{% block tournament_heading %}
  <span class="lg-code">{{ league.abbrev }}</span>
  Standings
{% endblock %}

{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {% if stage %}
          Stage · <span class="mono">{{ stage.name }}</span>
        {% else %}
          No active stage
        {% endif %}
      </div>
    </div>
    {% include "soccer/standings/_table.html" %}
  </div>
{% endblock %}
```

Create `templates/soccer/standings/_table.html`:

```html
{% comment %}
  Renders one ranked standings table. Inputs:
    - rows: iterable of soccer.standings.Row (rank, team, played, won,
      drawn, lost, goals_for, goals_against, goal_diff, points,
      resolved_by_fallback).
    - cut: optional CutInfo; when provided, qualifying_team_ids
      signals which rows are above the cut line.

  Designed as a pure partial — no Django URL reversing, no role checks.
  Consumers (host.html, later #30 public/html) provide their own
  chrome. Absent ``rows`` renders an empty state.
{% endcomment %}

{% if rows %}
  <table class="table standings">
    <thead>
      <tr>
        <th style="width:48px">#</th>
        <th>Team</th>
        <th class="num">P</th>
        <th class="num">W</th>
        <th class="num">D</th>
        <th class="num">L</th>
        <th class="num">GF</th>
        <th class="num">GA</th>
        <th class="num">GD</th>
        <th class="num">Pts</th>
      </tr>
    </thead>
    <tbody>
      {% for row in rows %}
        <tr>
          <td class="mono">{{ row.rank }}</td>
          <td>{{ row.team.name }}</td>
          <td class="num">{{ row.played }}</td>
          <td class="num">{{ row.won }}</td>
          <td class="num">{{ row.drawn }}</td>
          <td class="num">{{ row.lost }}</td>
          <td class="num">{{ row.goals_for }}</td>
          <td class="num">{{ row.goals_against }}</td>
          <td class="num">{{ row.goal_diff }}</td>
          <td class="num">{{ row.points }}</td>
        </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <div class="panel-empty">No standings to show.</div>
{% endif %}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: 5 tests PASS (2 URL reverse + 3 permissions).

- [ ] **Step 7: Commit**

```bash
git add soccer/standings_views.py soccer/urls.py \
    templates/soccer/standings/host.html templates/soccer/standings/_table.html \
    soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 host standings scaffolding (URLs + empty views)

Introduce soccer.standings_views with two TemplateView stubs —
LeagueStandingsRedirectView (leaf) and StageStandingsView
(per-stage) — under the existing /leagues/<abbrev>/... grammar.
Both are gated by PublicOrMemberMixin so private tournaments 404
for non-members. Empty templates (host.html + _table.html partial)
land in soccer/standings/ to anchor later task commits without
introducing a render.

- soccer/standings_views.py: two views, permissions wired
- soccer/urls.py: soccer:league_standings, soccer:stage_standings
- templates/soccer/standings/{host,_table}.html: chrome + partial
- 5 tests cover URL reversal + 200/404 permissions matrix
EOF
```

---

## Task 2: Leaf-URL redirect to current stage (or empty state)

`LeagueStandingsRedirectView` picks the default stage via `run_state.current_stage_for_league(league)`. When a stage is returned, issue a 302 to `soccer:stage_standings`. When `None`, render the host template with the "No active stage" empty state (already there from Task 1, just confirmed).

**Files:**

- Modify: `soccer/standings_views.py`
- Modify: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
from soccer.models import Match
from soccer.tests.factories import MatchFactory


@pytest.mark.django_db
class TestLeafRedirect:
    def test_redirects_to_current_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0)
        s1 = StageFactory(league=lg, order=1)
        MatchFactory(stage=s0, status=Match.Status.COMPLETED,
                     home_goals=1, away_goals=0,
                     reported_by=__import__("core").tests.factories.UserFactory(),
                     reported_at=__import__("django.utils").utils.timezone.now())
        # s1 has a scheduled match → "live" stage per run_state rule
        MatchFactory(stage=s1, status=Match.Status.SCHEDULED)
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        resp = client.get(leaf)
        assert resp.status_code == 302
        stage_url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s1.pk},
        )
        assert resp.url == stage_url

    def test_empty_state_when_no_reviewable_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        StageFactory(league=lg, order=0)
        # No matches at all → current_stage_for_league returns None
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        resp = client.get(leaf)
        assert resp.status_code == 200
        assert b"No active stage" in resp.content
```

Replace the awkward `__import__` calls with a clean local helper in the test file — add next to the existing factory imports at the top:

```python
from django.utils import timezone

from core.tests.factories import UserFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _completed(stage, home_goals, away_goals):
    """Seed a COMPLETED match with the reported_by/reported_at fields
    Match.clean() requires."""
    return MatchFactory(
        stage=stage,
        status=Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
```

Then `test_redirects_to_current_stage` uses `_completed(s0, 1, 0)` and `MatchFactory(stage=s1)` (default status SCHEDULED, default teams).

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestLeafRedirect -v`
Expected: `test_redirects_to_current_stage` fails (the leaf view currently returns 200 not 302); `test_empty_state_when_no_reviewable_stage` passes because Task 1 already renders "No active stage" when `stage` is None.

- [ ] **Step 3: Implement the redirect**

Replace `LeagueStandingsRedirectView` in `soccer/standings_views.py`:

```python
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.generic import TemplateView, View

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin, _StageScopedMixin
from soccer import run_state


class LeagueStandingsRedirectView(PublicOrMemberMixin, _LeagueScopedMixin, View):
    """Leaf URL: pick the current stage and redirect, else render empty.

    Uses ``run_state.current_stage_for_league`` so the default stage
    matches issue #48's match-derived "live stage" rule: first stage
    with a scheduled non-bye match, else highest-ordered stage with
    any non-bye matches, else ``None`` (empty state).
    """

    template_name = "soccer/standings/host.html"

    def get(self, request, *args, **kwargs):
        league = self.get_league()
        stage = run_state.current_stage_for_league(league)
        if stage is not None:
            return HttpResponseRedirect(
                reverse(
                    "soccer:stage_standings",
                    kwargs={
                        "slug": self.tournament.slug,
                        "abbrev": league.abbrev,
                        "pk": stage.pk,
                    },
                )
            )
        # Empty state: no reviewable stage in this league yet.
        from django.shortcuts import render

        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": league,
                "stage": None,
                "run_state": None,
            },
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 7 tests PASS (Task 1's 5 + 2 new).

- [ ] **Step 5: Commit**

```bash
git add soccer/standings_views.py soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 leaf URL redirects to current stage

LeagueStandingsRedirectView now consults
run_state.current_stage_for_league(league) to pick a default stage
and 302s to soccer:stage_standings. When the rule returns None
(league has no reviewable stage), the view falls through to the
"No active stage" empty state in host.html.

- Swap the TemplateView stub for a View with get()
- Redirect on hit; render empty state on miss
- Tests cover the redirect target and the empty-state body
EOF
```

---

## Task 3: Per-stage render with `StageRunState`

`StageStandingsView` now calls `run_state.get_stage_run_state(stage)` and passes the result to the template. `host.html` shows the ranked table via `_table.html` partial. Tests pin: columns populated, row order matches standings ranking.

**Files:**

- Modify: `soccer/standings_views.py`
- Modify: `templates/soccer/standings/host.html`
- Modify: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
from core.tests.factories import StageEntryFactory, TeamFactory


def _played(stage, home, away, hg, ag):
    """Completed match between specified teams."""
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.COMPLETED,
        home_goals=hg,
        away_goals=ag,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )


@pytest.mark.django_db
class TestStageStandingsRender:
    def test_rr_stage_renders_ranked_rows(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        t3 = TeamFactory(league=lg, name="Charlie")
        for team in (t1, t2, t3):
            StageEntryFactory(stage=stage, team=team)
        _played(stage, t1, t2, 2, 0)
        _played(stage, t1, t3, 2, 0)
        _played(stage, t2, t3, 1, 1)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200
        body = resp.content.decode()
        # All three teams rendered, Alpha first.
        alpha_pos = body.find("Alpha")
        bravo_pos = body.find("Bravo")
        charlie_pos = body.find("Charlie")
        assert 0 < alpha_pos < bravo_pos
        assert 0 < alpha_pos < charlie_pos

    def test_empty_stage_renders_empty_table(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200
        assert b"No standings to show" in resp.content

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=True)
        lg_a = LeagueFactory(tournament=t)
        lg_b = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg_b)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg_a.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestStageStandingsRender -v`
Expected: `test_rr_stage_renders_ranked_rows` fails — rows aren't in the template yet.

- [ ] **Step 3: Update the view to compute run-state**

Replace `StageStandingsView` in `soccer/standings_views.py`:

```python
class StageStandingsView(PublicOrMemberMixin, _StageScopedMixin, TemplateView):
    """Per-stage standings page. Delegates state to
    ``run_state.get_stage_run_state`` so completion + cut semantics
    are shared with the progress view (#49) and advance flow (#51).
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["run_state"] = run_state.get_stage_run_state(stage)
        return ctx
```

- [ ] **Step 4: Update `host.html` to render the table**

Replace the `tournament_content` block in `templates/soccer/standings/host.html`:

```html
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {% if stage %}
          Stage · <span class="mono">{{ stage.name }}</span>
        {% else %}
          No active stage
        {% endif %}
      </div>
    </div>

    {% if run_state %}
      {% include "soccer/standings/_table.html" with rows=run_state.standings_overall cut=run_state.cut %}
    {% else %}
      <div class="panel-empty">
        Nothing to show yet. Stages with completed or scheduled matches
        will appear here once a match is recorded.
      </div>
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 10 tests PASS (7 prior + 3 new).

- [ ] **Step 6: Commit**

```bash
git add soccer/standings_views.py templates/soccer/standings/host.html \
    soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 render per-stage standings via StageRunState

StageStandingsView now delegates to run_state.get_stage_run_state
and passes standings_overall into _table.html. Host template uses
the run_state presence to switch between rendered table, the
pre-existing no-active-stage empty state, and a
nothing-to-show-yet fallback for stages with no rows yet.

- View context now carries run_state (or None)
- host.html: single include of _table.html partial
- Tests pin ranked order (Alpha first), empty-table copy, and
  stage/league cross-resolution 404
EOF
```

---

## Task 4: Cut-line rule + `resolved_by_fallback` badges

When `StageRunState.cut` is present, `_table.html` marks rows whose team id is in `cut.qualifying_team_ids` vs not, drawing a thin accent rule between the last qualifier and the first non-qualifier. Rows with `resolved_by_fallback=True` get an inline "tie broken by start number" badge next to the rank cell.

**Files:**

- Modify: `templates/soccer/standings/_table.html`
- Modify: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
from soccer.tests.factories import SoccerStageConfigFactory


def _seed_source_link(target, source):
    target.soccer_config.seed_source_stage = source
    target.soccer_config.save(update_fields=["seed_source_stage"])


@pytest.mark.django_db
class TestCutLineAndFallbackBadges:
    def test_cut_line_renders_between_qualifiers_and_non(self, client):
        """With capacity=2 and 4 teams, the template should emit a
        data-cut="true" row marker on the first non-qualifier row so
        CSS can render the accent rule. Qualifying rows carry
        data-qualifies="true"; non-qualifying carry
        data-qualifies="false"."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        source = StageFactory(league=lg, order=0, stage_type="round_robin")
        target = StageFactory(league=lg, order=1, stage_type="single_elim")
        SoccerStageConfigFactory(stage=target, se_bracket_size=2)
        _seed_source_link(target, source)
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        t3 = TeamFactory(league=lg, name="Charlie")
        t4 = TeamFactory(league=lg, name="Delta")
        for team in (t1, t2, t3, t4):
            StageEntryFactory(stage=source, team=team)
        # All-pairs, deterministic so Alpha > Bravo > Charlie > Delta
        _played(source, t1, t2, 4, 0)
        _played(source, t1, t3, 4, 0)
        _played(source, t1, t4, 4, 0)
        _played(source, t2, t3, 3, 0)
        _played(source, t2, t4, 3, 0)
        _played(source, t3, t4, 2, 0)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": source.pk},
        )
        resp = client.get(url)
        body = resp.content.decode()
        assert 'data-qualifies="true"' in body  # Alpha, Bravo
        assert 'data-qualifies="false"' in body  # Charlie, Delta
        # The cut marker is on the first non-qualifier row
        assert 'data-cut="true"' in body
        # Exactly one cut row across the four data rows.
        assert body.count('data-cut="true"') == 1

    def test_no_cut_marker_when_stage_not_eligible_source(self, client):
        """When cut is None (no SE-seeded next stage), rows should
        NOT carry data-qualifies or data-cut markers."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg)
        t2 = TeamFactory(league=lg)
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _played(stage, t1, t2, 1, 0)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert 'data-cut=' not in body
        assert 'data-qualifies=' not in body

    def test_fallback_badge_rendered_for_marked_rows(self, client):
        """A row whose resolved_by_fallback=True should render the
        'tie broken by start number' badge. Craft a RR where teams
        finish tied on points + GD so standings.compute marks the
        losers with resolved_by_fallback=True."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        for team in (t1, t2):
            StageEntryFactory(stage=stage, team=team)
        _played(stage, t1, t2, 1, 1)  # draw
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        # Both teams tied on points+GD; fallback will have ranked one of
        # them with resolved_by_fallback=True.
        assert "tie broken by start number" in body
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestCutLineAndFallbackBadges -v`
Expected: all 3 fail — markers and badge not in the partial yet.

- [ ] **Step 3: Update `_table.html` to emit markers and badges**

Replace `templates/soccer/standings/_table.html`:

```html
{% comment %}
  Renders one ranked standings table. Inputs:
    - rows: iterable of soccer.standings.Row (rank, team, played, won,
      drawn, lost, goals_for, goals_against, goal_diff, points,
      resolved_by_fallback).
    - cut: optional CutInfo. When provided, rows with
      team.id in cut.qualifying_team_ids get data-qualifies="true";
      rows not in it get data-qualifies="false"; and the first row
      with data-qualifies="false" (or rank == cut.capacity + 1) gets
      an additional data-cut="true" marker so CSS can draw the
      accent rule between the last qualifier and first non-qualifier.

  Designed as a pure partial — no URL reversing, no role checks.
{% endcomment %}

{% if rows %}
  <table class="table standings">
    <thead>
      <tr>
        <th style="width:48px">#</th>
        <th>Team</th>
        <th class="num">P</th>
        <th class="num">W</th>
        <th class="num">D</th>
        <th class="num">L</th>
        <th class="num">GF</th>
        <th class="num">GA</th>
        <th class="num">GD</th>
        <th class="num">Pts</th>
      </tr>
    </thead>
    <tbody>
      {% for row in rows %}
        {% if cut %}
          {% if row.team.id in cut.qualifying_team_ids %}
            <tr data-qualifies="true">
          {% else %}
            {% if forloop.counter == cut.capacity|add:"1" %}
              <tr data-qualifies="false" data-cut="true">
            {% else %}
              <tr data-qualifies="false">
            {% endif %}
          {% endif %}
        {% else %}
          <tr>
        {% endif %}
          <td class="mono">
            {{ row.rank }}{% if row.resolved_by_fallback %}
              <span class="pill mute" title="Ranked by fallback (start number / seed / id)">tie broken by start number</span>
            {% endif %}
          </td>
          <td>{{ row.team.name }}</td>
          <td class="num">{{ row.played }}</td>
          <td class="num">{{ row.won }}</td>
          <td class="num">{{ row.drawn }}</td>
          <td class="num">{{ row.lost }}</td>
          <td class="num">{{ row.goals_for }}</td>
          <td class="num">{{ row.goals_against }}</td>
          <td class="num">{{ row.goal_diff }}</td>
          <td class="num">{{ row.points }}</td>
        </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <div class="panel-empty">No standings to show.</div>
{% endif %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 13 tests PASS (10 prior + 3 new).

- [ ] **Step 5: Commit**

```bash
git add templates/soccer/standings/_table.html soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 cut-line markers + fallback badges

Extend _table.html so each row carries data-qualifies="true|false"
when StageRunState.cut is present, and the first non-qualifier
row carries data-cut="true" so CSS draws the accent rule between
the last qualifier and the first non-qualifier. Rows whose
resolved_by_fallback flag is True render an inline "tie broken by
start number" badge next to the rank number.

- Markers inert when cut is None: no data-* attrs, no visual
  difference
- Badge copy matches the user-facing spec in issue #47
- Tests pin marker placement, marker absence when cut is None,
  and the badge text
EOF
```

---

## Task 5: RR multi-group — per-group tables plus overall

For round-robin stages with multiple groups, the host template renders one `_table.html` per group (sorted by group number) followed by the overall aggregate table. Swiss and single-group RR keep the single overall table from Task 3.

**Files:**

- Modify: `templates/soccer/standings/host.html`
- Modify: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
@pytest.mark.django_db
class TestRoundRobinMultiGroup:
    def test_multi_group_stage_renders_per_group_and_overall(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        # Two groups, two teams each
        g1_teams = [TeamFactory(league=lg, name=f"G1_{i}") for i in range(2)]
        g2_teams = [TeamFactory(league=lg, name=f"G2_{i}") for i in range(2)]
        for team in g1_teams:
            StageEntryFactory(stage=stage, team=team, group=1)
        for team in g2_teams:
            StageEntryFactory(stage=stage, team=team, group=2)
        m1 = _played(stage, g1_teams[0], g1_teams[1], 2, 0)
        m2 = _played(stage, g2_teams[0], g2_teams[1], 1, 1)
        m1.group = 1
        m1.save()
        m2.group = 2
        m2.save()
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        body = resp.content.decode()
        # Per-group headers
        assert "Group 1" in body
        assert "Group 2" in body
        # Overall header
        assert "Overall" in body
        # All four teams appear somewhere in the rendered body
        for team in g1_teams + g2_teams:
            assert team.name in body
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestRoundRobinMultiGroup -v`
Expected: FAIL — "Group 1" / "Group 2" / "Overall" not rendered.

- [ ] **Step 3: Render per-group + overall in `host.html`**

Replace the `tournament_content` block in `templates/soccer/standings/host.html`:

```html
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {% if stage %}
          Stage · <span class="mono">{{ stage.name }}</span>
        {% else %}
          No active stage
        {% endif %}
      </div>
    </div>

    {% if run_state %}
      {% if run_state.standings_by_group %}
        {% for group_num, group_rows in run_state.standings_by_group.items %}
          <div class="panel-subhead">Group {{ group_num }}</div>
          {% include "soccer/standings/_table.html" with rows=group_rows cut=None %}
        {% endfor %}
        <div class="panel-subhead">Overall</div>
        {% include "soccer/standings/_table.html" with rows=run_state.standings_overall cut=run_state.cut %}
      {% else %}
        {% include "soccer/standings/_table.html" with rows=run_state.standings_overall cut=run_state.cut %}
      {% endif %}
    {% else %}
      <div class="panel-empty">
        Nothing to show yet. Stages with completed or scheduled matches
        will appear here once a match is recorded.
      </div>
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 14 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add templates/soccer/standings/host.html soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 per-group + overall tables for multi-group RR

When StageRunState.standings_by_group is populated (multi-group
round-robin), host.html renders one _table.html per group with a
"Group N" subhead, followed by an "Overall" table that aggregates
all teams. Single-group RR and Swiss keep the single overall table
because run_state.standings_by_group is empty for them.

- Subhead copy matches the v3 linear-light mockup panel conventions
- Per-group tables omit the cut marker (cut belongs to the
  overall aggregate when single-elim targets seed from the whole
  stage)
- Test covers two 2-team groups with ranked rows rendered for each
EOF
```

---

## Task 6: Stage selector in the header

Add a small form in `host.html`'s `tournament_actions` block that lists the league's stages (excluding draft stages with no matches) as a native `<select>` posting via GET to `soccer:stage_standings`. When an option is chosen the browser navigates.

**Files:**

- Modify: `soccer/standings_views.py` — expose a `stages_for_selector` list in context.
- Modify: `templates/soccer/standings/host.html`.
- Modify: `soccer/tests/test_standings_views.py`.

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
@pytest.mark.django_db
class TestStageSelector:
    def test_selector_lists_reachable_stages_only(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding")
        s1 = StageFactory(league=lg, order=1, name="Groups")
        # s2 is draft with no matches — should not appear in selector
        s2 = StageFactory(league=lg, order=2, name="Playoffs")
        _played(s0, TeamFactory(league=lg), TeamFactory(league=lg), 1, 0)
        MatchFactory(stage=s1)  # scheduled
        # s2 intentionally has no matches
        del s2
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        assert "Seeding" in body
        assert "Groups" in body
        assert "Playoffs" not in body

    def test_selector_marks_current_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding")
        _played(s0, TeamFactory(league=lg), TeamFactory(league=lg), 1, 0)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        # Current stage's option has `selected`
        assert 'value="{}"'.format(s0.pk) in body
        assert "selected" in body
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestStageSelector -v`
Expected: FAIL — selector markup not rendered.

- [ ] **Step 3: Expose `stages_for_selector` in context**

Extend `StageStandingsView.get_context_data` and the Task-2 empty-state render path in `LeagueStandingsRedirectView`. Helper function added at module scope:

```python
def _selectable_stages(league):
    """Stages that should appear in the header selector.

    Excludes draft stages with no matches: nothing to navigate to.
    Returns stages ordered by ``order`` ascending.
    """
    from core.models import Stage

    return list(
        Stage.objects
        .filter(league=league)
        .filter(matches__isnull=False)
        .distinct()
        .order_by("order")
    )
```

Update `StageStandingsView`:

```python
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["run_state"] = run_state.get_stage_run_state(stage)
        ctx["stages_for_selector"] = _selectable_stages(self.get_league())
        return ctx
```

And the empty-state path in `LeagueStandingsRedirectView`:

```python
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": league,
                "stage": None,
                "run_state": None,
                "stages_for_selector": _selectable_stages(league),
            },
        )
```

- [ ] **Step 4: Render the selector in `host.html`**

Replace the `tournament_actions` block (add it if absent) in `templates/soccer/standings/host.html`:

```html
{% block tournament_actions %}
  {% if stages_for_selector %}
    <form method="get" class="inline-form"
          onchange="if(this.stage.value){window.location=this.stage.options[this.stage.selectedIndex].dataset.href}">
      <label class="muted" for="stage-select">Stage:</label>
      <select id="stage-select" name="stage">
        {% for s in stages_for_selector %}
          <option value="{{ s.pk }}"
                  data-href="{% url 'soccer:stage_standings' slug=tournament.slug abbrev=league.abbrev pk=s.pk %}"
                  {% if stage and s.pk == stage.pk %}selected{% endif %}>
            {{ s.name }}
          </option>
        {% endfor %}
      </select>
    </form>
  {% endif %}
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 16 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/standings_views.py templates/soccer/standings/host.html \
    soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 header stage selector

Host template now renders a <select>-based stage switcher in the
tournament_actions slot. Options list the league's stages that have
any matches (draft stages with no matches are hidden — nothing to
show). The current stage is marked ``selected``; picking any other
option navigates to soccer:stage_standings for that stage.

- New private helper _selectable_stages(league) centralises the
  filter so the empty-state render can expose the same list
- JS-free fallback is a plain <select> — change handler uses
  window.location for the navigation without form submission
- Tests pin membership (draft-without-matches excluded) and the
  selected marker on the current stage
EOF
```

---

## Task 7: "Updated Xs ago" header

Compute the maximum `Match.updated_at` for matches in scope and render a relative-time header so hosts know how fresh the table is. The header lives next to the stage selector in `tournament_actions`.

**Files:**

- Modify: `soccer/standings_views.py` — compute `last_updated_at`.
- Modify: `templates/soccer/standings/host.html`.
- Modify: `soccer/tests/test_standings_views.py`.

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
@pytest.mark.django_db
class TestLastUpdatedHeader:
    def test_header_shows_timesince_for_latest_match(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg)
        t2 = TeamFactory(league=lg)
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _played(stage, t1, t2, 1, 0)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert "Updated" in body
        assert "ago" in body

    def test_header_absent_when_no_matches(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert "Updated" not in body
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestLastUpdatedHeader -v`
Expected: FAIL — "Updated" not in the page body.

- [ ] **Step 3: Compute `last_updated_at` in the view**

Update `StageStandingsView.get_context_data` to include the timestamp:

```python
    def get_context_data(self, **kwargs):
        from django.db.models import Max
        from soccer.models import Match

        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["run_state"] = run_state.get_stage_run_state(stage)
        ctx["stages_for_selector"] = _selectable_stages(self.get_league())
        ctx["last_updated_at"] = (
            Match.objects.filter(stage=stage).aggregate(m=Max("updated_at"))["m"]
        )
        return ctx
```

(The `from ... import` lines inside `get_context_data` are intentional — these imports are only needed in this view; keeping them local avoids growing the top-of-file import list unless a future refactor hoists them.)

- [ ] **Step 4: Render the header in `host.html`**

Extend the `tournament_actions` block so the selector AND timestamp render in the same slot:

```html
{% block tournament_actions %}
  {% if last_updated_at %}
    <span class="muted">Updated {{ last_updated_at|timesince }} ago</span>
  {% endif %}
  {% if stages_for_selector %}
    <form method="get" class="inline-form"
          onchange="if(this.stage.value){window.location=this.stage.options[this.stage.selectedIndex].dataset.href}">
      <label class="muted" for="stage-select">Stage:</label>
      <select id="stage-select" name="stage">
        {% for s in stages_for_selector %}
          <option value="{{ s.pk }}"
                  data-href="{% url 'soccer:stage_standings' slug=tournament.slug abbrev=league.abbrev pk=s.pk %}"
                  {% if stage and s.pk == stage.pk %}selected{% endif %}>
            {{ s.name }}
          </option>
        {% endfor %}
      </select>
    </form>
  {% endif %}
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 18 tests PASS (16 prior + 2 new).

- [ ] **Step 6: Commit**

```bash
git add soccer/standings_views.py templates/soccer/standings/host.html \
    soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 "Updated Xs ago" header

Host template renders a relative-time header (via Django's
|timesince filter) showing when the latest match in scope was
updated, so hosts know at a glance whether the table reflects
recent results. Header is only shown when there is at least one
match to measure.

- Query for Max("updated_at") is scoped to the stage, one aggregate
  per view
- Header omitted on empty stages to avoid "Updated None ago"
- Tests cover both presence (has matches) and absence (no matches)
EOF
```

---

## Task 8: Link standings from league-detail page

Surface a "Standings" button on `templates/league/detail.html` so hosts can reach the page from the natural navigation point. One league-level button (uses the leaf URL to land on the default stage via redirect) plus a per-stage action column link.

**Files:**

- Modify: `templates/league/detail.html`
- Modify: `soccer/tests/test_standings_views.py`

- [ ] **Step 1: Write failing tests**

Append to `soccer/tests/test_standings_views.py`:

```python
@pytest.mark.django_db
class TestLeagueDetailLink:
    def test_league_detail_shows_standings_button(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        StageFactory(league=lg)
        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        body = client.get(url).content.decode()
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        assert leaf in body
        assert "Standings" in body
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_standings_views.py::TestLeagueDetailLink -v`
Expected: FAIL — leaf URL absent from league detail.

- [ ] **Step 3: Add the button to `league/detail.html`**

Modify the `meta-row` block near the top of the `tournament_content` block in `templates/league/detail.html`. Insert a new button before the existing "Teams" button:

Find:
```html
<div class="meta-row">
  <a class="btn" href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Teams</a>
```

Replace with:
```html
<div class="meta-row">
  <a class="btn"
     href="{% url 'soccer:league_standings' slug=tournament.slug abbrev=league.abbrev %}">Standings</a>
  <a class="btn" href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Teams</a>
```

Per-stage Standings link — add to the `stg-actions` / Actions td, before the "Manage entries" button:

Find:
```html
<td style="text-align:right;white-space:nowrap">
  <a class="btn btn-sm"
     href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Manage entries</a>
```

Replace with:
```html
<td style="text-align:right;white-space:nowrap">
  <a class="btn btn-sm"
     href="{% url 'soccer:stage_standings' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Standings</a>
  <a class="btn btn-sm"
     href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Manage entries</a>
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: all 19 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add templates/league/detail.html soccer/tests/test_standings_views.py
git commit -F - <<'EOF'
feat(soccer): #47 link standings from league detail

Add a league-level "Standings" button in the meta-row (uses the
leaf URL, so hosts land on the default stage via redirect) and a
per-stage "Standings" button in each stage row's action column.

- Leaf URL button is visible to anyone who can see the league
- Per-stage buttons appear next to the existing "Manage entries"
  button
- Test covers the leaf URL presence on league detail
EOF
```

---

## Task 9: Full-suite verification

Run the module suite and the project suite once more to catch regressions.

- [ ] **Step 1: Run the standings view suite**

Run: `uv run pytest soccer/tests/test_standings_views.py -v`
Expected: 19 tests PASS.

- [ ] **Step 2: Run the project suite**

Run: `uv run pytest -x`
Expected: the suite passes with one known pre-existing failure (`core/tests/test_tournament_views.py::TestHomeView::test_region_admin_sees_create_button`, template string drift unrelated to #47). All other tests pass.

- [ ] **Step 3: No commit required unless cleanup was needed.**

---

## Self-review checklist

Run this mental check against the spec at issue #47 before marking the plan done:

| Acceptance criterion | Task |
| --- | --- |
| URL: `/t/<slug>/leagues/<abbrev>/standings/` (leaf → redirect or empty) | 1, 2 |
| URL: `/t/<slug>/leagues/<abbrev>/stages/<pk>/standings/` | 1 |
| Permissions: `PublicOrMemberMixin`, private 404 | 1 |
| Stage selector in header | 6 |
| Table columns: rank, team, P, W, D, L, GF, GA, GD, Pts | 3 |
| Cut line when `StageRunState.cut` present | 4 |
| `resolved_by_fallback` badge inline next to rank | 4 |
| RR multi-group → per-group + overall | 5 |
| "Updated Xs ago" header | 7 |
| Template partial `_table.html` reusable by #30 | 1, 3, 4 |
| Tests: per-scope access | 1 |
| Tests: cut line renders at correct row | 4 |
| Tests: fallback badge rendered | 4 |
| Tests: multi-group render | 5 |
| Tests: no-active-stage empty state | 2 |
| Tests: leaf URL redirects to current stage | 2 |
| Tests: routes scoped to `leagues/<abbrev>/` grammar | 1 (cross-league 404 in Task 3) |

No placeholders. Every code step shows concrete code. URL names (`soccer:league_standings`, `soccer:stage_standings`), view class names (`LeagueStandingsRedirectView`, `StageStandingsView`), template paths, helper names (`_selectable_stages`), and context keys (`run_state`, `stages_for_selector`, `last_updated_at`) are consistent across tasks.
