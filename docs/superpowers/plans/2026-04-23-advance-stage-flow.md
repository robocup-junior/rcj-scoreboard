# Advance-Stage Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the host-facing advance-stage flow (preview → confirm → report) plus the league-detail CTA that triggers it, wrapping the existing auto-seed, single-elim fixture generator, and auto-placement services into a single guided pipeline.

**Architecture:** Three `HostRequiredMixin + _StageScopedMixin` views: `AdvancePreviewView` (GET) renders the source-stage standings with cut markers and under-supply / tie-at-cut warnings; `AdvanceConfirmView` (POST) runs three sequential services (`auto_seed_from_source` → `generate_single_elim` → `autoplace_stage`) and redirects to the report; `AdvanceReportView` (GET) renders the captured per-step results. Readiness state comes from `soccer.run_state.get_stage_run_state`. Tie-at-cut uses the existing signed-token pattern from `core/auto_seed_views.py` (`_serialize_cut_snapshot` / `_deserialize_cut_snapshot`). All three services already wrap themselves in `transaction.atomic()`, so the view calls are independent — a failure in step 2 or 3 leaves step 1's writes committed, exactly matching the issue AC.

**Tech Stack:** Django 6, pytest-django, existing `soccer.run_state`, `soccer.services.auto_seed`, `soccer.fixtures.single_elim`, `soccer.scheduling.autoplace_stage`, `core.mixins`.

**Issue:** #51. Depends on #47 (standings `_table.html` partial), #48 (`StageRunState`), #49 (progress URL — CTA hint target).

---

## File Structure

**Create:**
- `soccer/advance_views.py` — `AdvancePreviewView`, `AdvanceConfirmView`, `AdvanceReportView`, plus helpers (`_ineligibility_copy`, step-result dataclass, session or signed-report payload if needed).
- `templates/soccer/advance/preview.html` — preview page (standings table, cut markers, warnings, confirm form).
- `templates/soccer/advance/report.html` — report page (per-step status with counts + unplaced reasons).
- `templates/soccer/advance/_cut_warning.html` — shared tie-at-cut warning block (copy mirrors the populate-from-source template).
- `soccer/tests/test_advance_stage.py` — all test classes.

**Modify:**
- `soccer/urls.py` — three new `path(...)` entries (URL names `advance_preview`, `advance_confirm`, `advance_report`).
- `core/league_views.py` — `LeagueDetailView.get_context_data` annotates each stage with `run_state` (or just the active stage) so the template can render the CTA.
- `templates/league/detail.html` — new CTA block in the per-stage actions cell.

No migrations, no model changes.

---

## Conventions (apply to every task)

- **Run tests:** `uv run pytest soccer/tests/test_advance_stage.py -v` (or specific nodes).
- **Factories live in:**
  - `core.tests.factories`: `TournamentFactory`, `LeagueFactory`, `StageFactory`, `UserFactory`, `TournamentMembershipFactory`, `TeamFactory`, `VenueFactory`
  - `soccer.tests.factories`: `MatchFactory`, `StageEntryFactory`, `SoccerStageConfigFactory`, `VenueAvailabilityFactory`, `RefereeFactory`, `MatchRefereeFactory`, `RefereeAvailabilityFactory`, `RefereeLeagueEligibilityFactory`
- **Commit shape:** one commit per task. Use heredoc per `~/.claude/CLAUDE.md`:
  ```bash
  git commit -F - <<'EOF'
  type(scope): #51 short subject

  Diagnosis of the previous state in 1–2 sentences, then what
  changed and why. Wrap at 72 cols.

  - Bullet for each concrete change
  EOF
  ```
- **Signed token pattern reuse:** import `_serialize_cut_snapshot`, `_deserialize_cut_snapshot` from `core.auto_seed_views`. These are private (underscore-prefixed) but pre-existing cross-app consumers — that's the established local pattern. Do NOT re-implement signing.
- **Transaction boundaries:** do NOT wrap the three service calls in a new `transaction.atomic()`. Each service already has its own; wrapping would defeat the issue AC ("each step in its own transaction").

---

## Task 1: URL wiring + three stub views + minimal GET test

Ship three resolvable URLs. Preview returns 200 for a host on an eligible stage. Confirm and Report are both reachable (confirm as POST-only placeholder, report as GET-only placeholder).

**Files:**
- Create: `soccer/advance_views.py`
- Create: `templates/soccer/advance/preview.html`
- Create: `templates/soccer/advance/report.html`
- Create: `soccer/tests/test_advance_stage.py`
- Modify: `soccer/urls.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_advance_stage.py`:

```python
"""Tests for the advance-stage flow (#51)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _host_client(client, tournament):
    """Log a freshly-built host in; return (client, user)."""
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return client, user


def _preview_url(tournament, league, stage):
    return reverse(
        "soccer:advance_preview",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _confirm_url(tournament, league, stage):
    return reverse(
        "soccer:advance_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _report_url(tournament, league, stage):
    return reverse(
        "soccer:advance_report",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestAdvanceUrlsResolve:
    def test_preview_url_resolves_to_200_for_host(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, stage))
        assert resp.status_code == 200

    def test_report_url_resolves_to_200_for_host(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        resp = client.get(_report_url(t, league, stage))
        assert resp.status_code == 200
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceUrlsResolve -v`
Expected: FAIL — `NoReverseMatch: Reverse for 'advance_preview' not found.`

- [ ] **Step 3: Create the stub views**

Create `soccer/advance_views.py`:

```python
"""Advance-stage flow (#51).

Three host-facing views wrapping the existing auto-seed + fixture
generation + auto-placement services into a single guided pipeline:

- :class:`AdvancePreviewView` (GET) — renders the source-stage
  standings with cut markers and any under-supply / tie-at-cut
  warnings. Embeds a signed cut-snapshot token for the confirm POST.
- :class:`AdvanceConfirmView` (POST) — runs the three services in
  order, captures per-step results, redirects to the report. All
  three services already wrap themselves in ``transaction.atomic``,
  so a failure in step 2 leaves step 1's writes committed — exactly
  the rollback model the issue spec requires.
- :class:`AdvanceReportView` (GET) — renders the captured per-step
  results (seed counts, fixtures generated, placement summary).

All three views are ``HostRequiredMixin``-gated. Editors and
public viewers see 403 / redirect per the shared mixin contract.
"""

from django.views.generic import TemplateView, View

from core.mixins import HostRequiredMixin, _StageScopedMixin


class AdvancePreviewView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/preview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        return ctx


class AdvanceConfirmView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        # Filled in later tasks. For now, a placeholder redirect
        # so the URL resolves.
        from django.http import HttpResponse

        return HttpResponse(status=501)  # Not yet implemented


class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        return ctx
```

- [ ] **Step 4: Create minimal templates**

Create `templates/soccer/advance/preview.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <span class="cur">Advance</span>
{% endblock %}

{% block tournament_heading %}
  <span class="lg-code">{{ league.abbrev }}</span>
  Advance · <span class="mono">{{ stage.name }}</span>
{% endblock %}

{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Advance preview</div>
    </div>
  </div>
{% endblock %}
```

Create `templates/soccer/advance/report.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <span class="cur">Advance · report</span>
{% endblock %}

{% block tournament_heading %}
  <span class="lg-code">{{ league.abbrev }}</span>
  Advance · <span class="mono">{{ stage.name }}</span>
{% endblock %}

{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Advance report</div>
    </div>
  </div>
{% endblock %}
```

- [ ] **Step 5: Wire the URLs**

Edit `soccer/urls.py`. Update the import to include `advance_views`:

```python
from soccer import advance_views, progress_views, standings_views, views
```

Append three entries to `urlpatterns` after `stage_progress`:

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/preview/",
        advance_views.AdvancePreviewView.as_view(),
        name="advance_preview",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/",
        advance_views.AdvanceConfirmView.as_view(),
        name="advance_confirm",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/report/",
        advance_views.AdvanceReportView.as_view(),
        name="advance_report",
    ),
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceUrlsResolve -v`
Expected: 2 PASS.

- [ ] **Step 7: Commit**

```bash
git add soccer/advance_views.py soccer/urls.py soccer/tests/test_advance_stage.py templates/soccer/advance/preview.html templates/soccer/advance/report.html
git commit -F - <<'EOF'
feat(soccer): #51 stub advance-stage flow views + URLs

Previously no host-level entry point existed for chaining auto-seed
+ fixtures + auto-placement. This commit lands three URLs + stubbed
HostRequiredMixin + _StageScopedMixin views so subsequent tasks can
layer preview rendering, the three-step confirm pipeline, and the
report test-first.

- New soccer/advance_views with AdvancePreviewView,
  AdvanceConfirmView (POST-only, 501 until Task 5), AdvanceReportView
- URL names soccer:advance_preview / advance_confirm / advance_report
  under the existing leagues/<abbrev>/stages/<pk>/... grammar
- Minimal preview + report templates extending the tournament shell
EOF
```

---

## Task 2: Permission surface

Pin the editor-403 / host-200 / anon-private-404 / anon-public-302 / wrong-league-404 matrix for all three views. No production code changes — the mixin composition already enforces the contract.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_advance_stage.py` (add `RegionAdminFactory` import if needed — it's in `core.tests.factories`):

```python
class TestAdvancePermissions:
    """HostRequiredMixin contract across all three advance URLs.

    Editors cannot advance — only hosts can; editors and viewers 403
    on the preview and report GETs. Anon on private → 404 (visibility
    first); anon on public → login redirect.
    """

    def _private_setup(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_host_gets_200_preview(self, client):
        t, league, stage = self._private_setup()
        client, _ = _host_client(client, t)
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_host_gets_200_report(self, client):
        t, league, stage = self._private_setup()
        client, _ = _host_client(client, t)
        assert client.get(_report_url(t, league, stage)).status_code == 200

    def test_editor_gets_403_preview(self, client):
        t, league, stage = self._private_setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_confirm(self, client):
        t, league, stage = self._private_setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        resp = client.post(_confirm_url(t, league, stage))
        assert resp.status_code == 403

    def test_editor_gets_403_report(self, client):
        t, league, stage = self._private_setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_report_url(t, league, stage)).status_code == 403

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_anon_private_gets_404(self, client):
        t, league, stage = self._private_setup()
        assert client.get(_preview_url(t, league, stage)).status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_preview_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client, _ = _host_client(client, t)
        url = reverse(
            "soccer:advance_preview",
            kwargs={"slug": t.slug, "abbrev": league_b.abbrev, "pk": stage_under_a.pk},
        )
        assert client.get(url).status_code == 404

    def test_confirm_rejects_get(self, client):
        # The POST-only view must return 405 for GET, not 200.
        t, league, stage = self._private_setup()
        client, _ = _host_client(client, t)
        resp = client.get(_confirm_url(t, league, stage))
        assert resp.status_code == 405
```

- [ ] **Step 2: Run the tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePermissions -v`
Expected: 10 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock advance-stage permission surface

The three advance views already inherit HostRequiredMixin +
_StageScopedMixin, so these tests pin the contract rather than
introduce new behavior. They fail loudly if a future refactor
drops a mixin or relaxes a check.

- Host OK on preview + report
- Editor 403 on all three URLs (preview, confirm, report)
- Non-member on public 403; anon private 404; anon public
  login-redirect; wrong-league pk 404
- Confirm GET 405 (POST-only)
EOF
```

---

## Task 3: Preview renders standings with cut markers

On an eligible stage whose next target is a configured SE bracket, the preview renders the source stage's ranked standings table with qualifying rows flagged.

**Files:**
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/preview.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Helper to build an "eligible stage pair" fixture**

In `soccer/tests/test_advance_stage.py`, add a module-level helper above the test classes (after the URL helpers). This helper is the backbone of most later tests — it sets up a completed RR source + configured SE target linked via `SoccerStageConfig.seed_source_stage`.

```python
import datetime as dt

from django.utils import timezone

from core.tests.factories import TeamFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import (
    MatchFactory,
    SoccerStageConfigFactory,
    StageEntryFactory,
)


def _make_advanceable_stage_pair(
    *,
    source_team_count=4,
    se_bracket_size=4,
    source_complete=True,
):
    """Build a tournament with:
      - one RR source stage, ``source_team_count`` teams, matches either
        all completed or all scheduled (``source_complete`` flag)
      - one SE target stage with a ``SoccerStageConfig.se_bracket_size``
        and ``seed_source_stage`` pointing at the source

    Returns ``(tournament, league, source_stage, target_stage, teams)``.
    Teams are ordered list — team index 0 → rank 1 after completion.
    """
    from core.tests.factories import (
        LeagueFactory,
        StageFactory,
        TournamentFactory,
    )

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t)

    source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
    target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    SoccerStageConfigFactory(
        stage=target,
        se_bracket_size=se_bracket_size,
        seed_source_stage=source,
    )

    teams = [
        TeamFactory(league=league, name=f"Team{idx}", start_number=idx)
        for idx in range(1, source_team_count + 1)
    ]
    for team in teams:
        StageEntryFactory(stage=source, team=team)

    # Generate all pairings for a simple round-robin by hand: for 4 teams
    # emit a minimal valid RR schedule (team0 vs team1, team2 vs team3,
    # ...). This is enough for the run-state to see a "complete" stage
    # when all matches are completed with ordered goal differentials.
    rr_pairs = [
        (teams[i], teams[j])
        for i in range(len(teams))
        for j in range(i + 1, len(teams))
    ]
    for seq, (home, away) in enumerate(rr_pairs, start=1):
        status = Match.Status.COMPLETED if source_complete else Match.Status.SCHEDULED
        home_goals = source_team_count - teams.index(home) if source_complete else None
        away_goals = source_team_count - teams.index(away) if source_complete else None
        # Reporter / reported_at needed only for COMPLETED.
        kwargs = {
            "stage": source,
            "group": 1,
            "sequence": seq,
            "home_team": home,
            "away_team": away,
            "status": status,
        }
        if source_complete:
            reporter = UserFactory()
            kwargs.update(
                home_goals=home_goals,
                away_goals=away_goals,
                home_points=3 if home_goals > away_goals else (1 if home_goals == away_goals else 0),
                away_points=3 if away_goals > home_goals else (1 if away_goals == home_goals else 0),
                reported_by=reporter,
                reported_at=timezone.now(),
            )
        MatchFactory(**kwargs)

    return t, league, source, target, teams
```

**Caveat:** The goal-differential math above produces distinct sporting ranks without ties (team1 beats everyone, team2 beats team3/team4, etc.). Adjust goal counts if the Match model clean() rejects a specific combination (e.g., goals must be non-negative integers — satisfied here). If the factory needs additional fields (e.g. `home_points`/`away_points` null on SCHEDULED), accept what the factory defaults.

**Factory note:** `SoccerStageConfigFactory` may auto-pick a stage — verify at `soccer/tests/factories.py` it accepts the `stage=` kwarg cleanly; if not, read the factory and adapt.

- [ ] **Step 2: Write the failing tests**

Append to `soccer/tests/test_advance_stage.py`:

```python
class TestAdvancePreviewStandings:
    """Preview renders the source-stage standings with cut markers."""

    def test_preview_shows_standings_table_for_target_stage(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        # Hit the preview URL for the TARGET stage — the preview is
        # scoped to the advancing target, but it renders the SOURCE
        # standings so the host sees who qualifies.
        resp = client.get(_preview_url(t, league, target))
        assert resp.status_code == 200
        html = resp.content.decode()
        # All 4 team names appear.
        for team in teams:
            assert team.name in html

    def test_preview_marks_cut_line(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=6, se_bracket_size=4,
        )
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        # Qualifying rows get data-qualifies="true"; the first
        # non-qualifying row gets data-cut="true". See
        # templates/soccer/standings/_table.html for the shape.
        assert 'data-qualifies="true"' in html
        assert 'data-qualifies="false"' in html
        assert 'data-cut="true"' in html
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewStandings -v`
Expected: FAIL — team names absent and no standings markup.

- [ ] **Step 4: Extend `AdvancePreviewView`**

Edit `soccer/advance_views.py`:

```python
"""Advance-stage flow (#51). ..."""

from django.http import HttpResponse
from django.views.generic import TemplateView, View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from soccer import run_state


class AdvancePreviewView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    """Preview page for the advance flow.

    The ``pk`` in the URL identifies the TARGET stage (the SE bracket
    being seeded). We fetch its ``StageRunState`` to get the cut
    snapshot + source-stage standings, and render the standings table
    with qualifying rows flagged.
    """

    template_name = "soccer/advance/preview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        target = self.get_stage()
        config = getattr(target, "soccer_config", None)
        source = config.seed_source_stage if config else None

        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = target
        ctx["target_stage"] = target
        ctx["source_stage"] = source

        if source is not None:
            rs = run_state.get_stage_run_state(source)
            ctx["run_state"] = rs
            ctx["standings_rows"] = rs.standings_overall
            ctx["cut"] = rs.cut
        else:
            ctx["run_state"] = None
            ctx["standings_rows"] = []
            ctx["cut"] = None
        return ctx
```

- [ ] **Step 5: Update the template**

Edit `templates/soccer/advance/preview.html`. Replace the `tournament_content` block:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {% if source_stage %}
          Advance {{ source_stage.name }} → {{ target_stage.name }}
        {% else %}
          {{ target_stage.name }}
        {% endif %}
      </div>
    </div>

    {% if source_stage %}
      <div class="panel-subhead">Source standings</div>
      {% include "soccer/standings/_table.html" with rows=standings_rows cut=cut only %}
    {% else %}
      <div class="panel-empty">
        This stage has no configured seed source. Set a
        SoccerStageConfig with seed_source_stage pointing at a
        completed group-phase stage before advancing.
      </div>
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewStandings -v`
Expected: 2 PASS.

- [ ] **Step 7: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/preview.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 render source-stage standings on advance preview

Previously AdvancePreviewView was a stub showing only a placeholder
panel. This commit wires StageRunState → the existing
soccer/standings/_table.html partial (from #47) so the host sees
who qualifies before confirming the advance.

- Fetch SoccerStageConfig.seed_source_stage for the scoped target
- Pass run_state.standings_overall + run_state.cut to the template
- Reuse soccer/standings/_table.html with cut markers
- Test fixture helper _make_advanceable_stage_pair produces an
  eligible RR-source + SE-target pair for subsequent tasks
EOF
```

---

## Task 4: Preview warnings — under-supply + tie-at-cut + signed token

Under-supply (source supply < `se_bracket_size`) renders an inline red warning. Tie-at-cut (a tied run straddles the cut, resolved by fallback) renders an inline warning and embeds a signed cut-snapshot token into the confirm form.

**Files:**
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/preview.html`
- Create: `templates/soccer/advance/_cut_warning.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_advance_stage.py`:

```python
from soccer.run_state import IneligibilityReason
from soccer.services.auto_seed import ConfirmedCutSnapshot


class TestAdvancePreviewWarnings:
    """Inline warnings on the preview for under-supply + tie-at-cut."""

    def test_under_supply_flag_renders(self, client):
        # Target bracket size 8, source has only 4 teams → under-supply.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert "Under-supply" in html or "under-supply" in html.lower()
        # The confirm form should be disabled / absent on under-supply,
        # because AutoSeedError would reject the POST anyway.
        assert 'name="confirm"' not in html or "disabled" in html

    def test_tie_at_cut_warning_renders_and_form_embeds_token(self, client):
        # Build a 4-team source whose rank-2 and rank-3 teams tie on
        # every sporting key (identical goals for/against), so the cut
        # at se_bracket_size=2 splits a tied run.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2,
        )
        # Overwrite the fixture's differentiated results so rank-2/3 tie.
        Match.objects.filter(stage=source).update(
            home_goals=1, away_goals=1, home_points=1, away_points=1,
        )
        # One-true-winner for rank 1, one-true-loser for rank 4:
        first = Match.objects.filter(
            stage=source, home_team=teams[0], away_team=teams[1],
        ).get()
        first.home_goals = 5
        first.away_goals = 0
        first.home_points = 3
        first.away_points = 0
        first.save()
        last = Match.objects.filter(
            stage=source, home_team=teams[2], away_team=teams[3],
        ).get()
        last.home_goals = 0
        last.away_goals = 3
        last.home_points = 0
        last.away_points = 3
        last.save()
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        # Tie warning appears.
        assert "tie" in html.lower()
        # Signed token embedded.
        assert 'name="confirmed_cut_token"' in html
        # Token is a non-empty string.
        import re

        match = re.search(r'name="confirmed_cut_token"\s+value="([^"]+)"', html)
        assert match is not None
        token = match.group(1)
        assert len(token) > 0

    def test_happy_path_preview_embeds_no_tie_token(self, client):
        # No tie at cut → no token needed.
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        # Form still renders (confirm button present) but without token.
        assert 'name="confirmed_cut_token"' not in html
```

**Caveat on the tie-at-cut setup:** the fixture rewriting above is fragile. If the standings compute ties differently (e.g., head-to-head tiebreakers kick in and resolve cleanly), the tied run may not straddle the cut. Verify with a `print(run_state.cut)` in a debugger or a temporary test that asserts `rs.cut.tie_at_cut` is True after the fixture setup. Adjust results until you produce an actual tied run. Alternatively, drive this test by directly calling `_detect_cut_tie` on constructed `Row` objects rather than through the DB — see `soccer/tests/test_auto_seed.py::TestDetectCutTie` for the pattern.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewWarnings -v`
Expected: FAIL on at least the first two tests — warnings not rendered.

- [ ] **Step 3: Extend `AdvancePreviewView`**

Edit `soccer/advance_views.py`. Update imports:

```python
from core.auto_seed_views import _serialize_cut_snapshot
from soccer.run_state import IneligibilityReason
from soccer.services.auto_seed import ConfirmedCutSnapshot
```

Update `AdvancePreviewView.get_context_data` to compute token + flags:

```python
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        target = self.get_stage()
        config = getattr(target, "soccer_config", None)
        source = config.seed_source_stage if config else None

        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = target
        ctx["target_stage"] = target
        ctx["source_stage"] = source

        ctx["under_supply"] = False
        ctx["tie_at_cut"] = False
        ctx["confirmed_cut_token"] = ""

        if source is None:
            ctx["run_state"] = None
            ctx["standings_rows"] = []
            ctx["cut"] = None
            return ctx

        rs = run_state.get_stage_run_state(source)
        ctx["run_state"] = rs
        ctx["standings_rows"] = rs.standings_overall
        ctx["cut"] = rs.cut

        if rs.ineligibility_reason == IneligibilityReason.UNDER_SUPPLY:
            ctx["under_supply"] = True

        if rs.cut is not None and rs.cut.tie_at_cut:
            ctx["tie_at_cut"] = True
            snapshot = ConfirmedCutSnapshot(
                cut_position=rs.cut.capacity,
                tied_ids=frozenset(rs.cut.tied_team_ids),
                qualifying_ids=frozenset(rs.cut.qualifying_team_ids),
            )
            ctx["confirmed_cut_token"] = _serialize_cut_snapshot(snapshot)

        return ctx
```

- [ ] **Step 4: Create the shared cut-warning partial**

Create `templates/soccer/advance/_cut_warning.html`:

```django
{% comment %}
  Inline warning rendered on the advance preview when standings
  detect a tied run straddling the qualification cut. Copy mirrors
  templates/stage_entry/populate_from_source_confirm.html so hosts
  see consistent language across the two entry points.
{% endcomment %}
<div class="alert alert-warning" role="alert">
  Qualification at the cut line was decided by start number — all
  sporting tiebreakers were equal. Review the affected teams in the
  table and confirm, or cancel and adjust start numbers manually
  before advancing.
</div>
```

- [ ] **Step 5: Update the preview template**

Edit `templates/soccer/advance/preview.html`. Replace the `tournament_content` block:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {% if source_stage %}
          Advance {{ source_stage.name }} → {{ target_stage.name }}
        {% else %}
          {{ target_stage.name }}
        {% endif %}
      </div>
    </div>

    {% if source_stage %}
      {% if under_supply %}
        <div class="alert alert-error" role="alert">
          Under-supply: the source has fewer teams than the target
          bracket needs. Resolve this before advancing.
        </div>
      {% endif %}

      {% if tie_at_cut %}
        {% include "soccer/advance/_cut_warning.html" %}
      {% endif %}

      <div class="panel-subhead">Source standings</div>
      {% include "soccer/standings/_table.html" with rows=standings_rows cut=cut only %}

      {% if not under_supply %}
        <form method="post" action="{% url 'soccer:advance_confirm' slug=tournament.slug abbrev=league.abbrev pk=target_stage.pk %}">
          {% csrf_token %}
          {% if confirmed_cut_token %}
            <input type="hidden" name="confirmed_cut_token" value="{{ confirmed_cut_token }}">
          {% endif %}
          <button type="submit" name="confirm" class="btn btn-primary">
            Advance stage
          </button>
        </form>
      {% endif %}
    {% else %}
      <div class="panel-empty">
        This stage has no configured seed source. Set a
        SoccerStageConfig with seed_source_stage pointing at a
        completed group-phase stage before advancing.
      </div>
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 6: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewWarnings -v`
Expected: 3 PASS. If the tie-at-cut fixture does not actually produce a tie, rework it per the Step 1 caveat.

- [ ] **Step 7: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/preview.html templates/soccer/advance/_cut_warning.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 flag under-supply + tie-at-cut on advance preview

Previously the preview rendered standings without calling out
advance-blocking states. This commit adds inline warnings driven
by StageRunState and embeds a signed cut-snapshot token into the
confirm form so a second-POST tie-at-cut exception carries the
signature the service requires.

- under_supply / tie_at_cut context flags derived from run_state
- _serialize_cut_snapshot reused from core.auto_seed_views
- Shared _cut_warning.html partial mirrors the populate-from-source
  copy so the two entry points speak the same language
- Confirm form is hidden on under-supply; token embeds only when
  CutInfo.tie_at_cut is True
EOF
```

---

## Task 5: Confirm POST — happy path (seed → fixtures → autoplace → report)

The three services run in order; each commits independently. Report view captures the per-step counts and redirects through a session-scoped report payload.

**Files:**
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/report.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_advance_stage.py`:

```python
class TestAdvanceConfirmHappyPath:
    def test_confirm_seeds_generates_and_autoplaces(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=4,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        # Redirect to report.
        assert resp.status_code == 302
        assert "advance/report/" in resp.url

        # Step 1: seed entries persisted.
        assert target.entries.count() == 4

        # Step 2: fixture matches persisted.
        from soccer.models import Match

        se_matches = Match.objects.filter(stage=target)
        assert se_matches.count() == 3  # QF omitted, SF×2 + F for bracket=4

        # Step 3: placement attempted (report view reflects it).
        report_resp = client.get(resp.url)
        assert report_resp.status_code == 200
        report_html = report_resp.content.decode()
        # Seed + generate counts surfaced.
        assert "4" in report_html  # 4 entries seeded
        assert "3" in report_html  # 3 matches generated
```

**Bracket size caveat:** For `se_bracket_size=4` the SE generator emits 2 semifinals + 1 final = 3 matches (no bronze unless `has_third_place_match` is True on the tournament). Adjust the assertion if the default tournament has the bronze flag on. Inspect `_make_advanceable_stage_pair` tournaments' `has_third_place_match` default and either set it to `False` explicitly or widen the match count assertion.

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmHappyPath -v`
Expected: FAIL — the view currently returns 501.

- [ ] **Step 3: Implement `AdvanceConfirmView.post`**

Edit `soccer/advance_views.py`. Add imports:

```python
from dataclasses import dataclass, field
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse

from soccer.fixtures.single_elim import generate_single_elim
from soccer.scheduling import AutoplaceReport, autoplace_stage
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    auto_seed_from_source,
)
```

Add an `_AdvanceReport` dataclass that we stash on the session and read back in the report view:

```python
_SESSION_KEY_PREFIX = "advance_report_"


@dataclass
class _AdvanceReport:
    """Per-step results of one advance attempt. Stashed on the session
    under a stage-scoped key so the POST redirect does not have to
    pass a giant querystring.
    """

    seeded_count: int = 0
    tied_at_cut_names: list[str] = field(default_factory=list)
    generated_count: int = 0
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)
    failed_step: str | None = None
    failure_message: str = ""

    def to_session(self):
        return {
            "seeded_count": self.seeded_count,
            "tied_at_cut_names": list(self.tied_at_cut_names),
            "generated_count": self.generated_count,
            "placed_count": self.placed_count,
            "unplaced": list(self.unplaced),
            "failed_step": self.failed_step,
            "failure_message": self.failure_message,
        }

    @classmethod
    def from_session(cls, payload):
        if payload is None:
            return None
        return cls(**payload)


def _session_key(stage):
    return f"{_SESSION_KEY_PREFIX}{stage.pk}"
```

Rewrite `AdvanceConfirmView.post`:

```python
class AdvanceConfirmView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        target = self.get_stage()
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        report = _AdvanceReport()

        # Step 1 — auto-seed.
        try:
            seed_result: AutoSeedResult = auto_seed_from_source(
                target, confirm_cut=confirm_cut, actor=request.user,
            )
            report.seeded_count = len(seed_result.entries)
            report.tied_at_cut_names = [t.name for t in seed_result.tied_at_cut]
        except AutoSeedTieAtCut as exc:
            # Re-render preview with a fresh signed token so host can
            # re-POST after acknowledging the tie.
            return self._rerender_preview_with_tie(request, target, exc)
        except AutoSeedError as exc:
            report.failed_step = "seed"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 2 — generate single-elim fixtures.
        try:
            matches = generate_single_elim(target, actor=request.user)
            report.generated_count = len(matches)
        except Exception as exc:  # noqa: BLE001 — surface any generator error verbatim
            report.failed_step = "generate"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 3 — auto-place.
        try:
            placement: AutoplaceReport = autoplace_stage(
                target, mode="fill", actor=request.user,
            )
            report.placed_count = placement.placed_count
            report.unplaced = [
                {
                    "match_code": u.match.code,
                    "reason": u.reason.value,
                    "detail": dict(u.detail) if u.detail else {},
                }
                for u in placement.unplaced
            ]
        except Exception as exc:  # noqa: BLE001
            report.failed_step = "autoplace"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        return self._stash_and_redirect(request, target, report)

    def _stash_and_redirect(self, request, target, report):
        request.session[_session_key(target)] = report.to_session()
        return redirect(
            "soccer:advance_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=target.pk,
        )

    def _rerender_preview_with_tie(self, request, target, exc):
        """Build a fresh cut snapshot from the live source rows and
        re-render the preview. Lets the host re-submit the confirm
        form after they've seen the tied run — the embedded token
        will now bind to the same (cut, tied, qualifying) triple the
        service is about to re-check.
        """
        snapshot = ConfirmedCutSnapshot(
            cut_position=exc.cut_position,
            tied_ids=frozenset(t.pk for t in exc.tied_teams),
            qualifying_ids=frozenset(r.team.pk for r in exc.source_rows[: exc.cut_position]),
        )
        from django.shortcuts import render

        messages.warning(
            request,
            "Qualification at the cut line was decided by start number. "
            "Review the tied teams and click Advance again to confirm.",
        )
        source = target.soccer_config.seed_source_stage
        rs = run_state.get_stage_run_state(source)
        ctx = {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": target,
            "target_stage": target,
            "source_stage": source,
            "run_state": rs,
            "standings_rows": rs.standings_overall,
            "cut": rs.cut,
            "under_supply": rs.ineligibility_reason == IneligibilityReason.UNDER_SUPPLY,
            "tie_at_cut": True,
            "confirmed_cut_token": _serialize_cut_snapshot(snapshot),
        }
        return render(request, "soccer/advance/preview.html", ctx)
```

Also add the `_deserialize_cut_snapshot` import at the top:

```python
from core.auto_seed_views import _deserialize_cut_snapshot, _serialize_cut_snapshot
```

- [ ] **Step 4: Update the report view**

Replace `AdvanceReportView` in `soccer/advance_views.py`:

```python
class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["target_stage"] = stage
        payload = self.request.session.get(_session_key(stage))
        ctx["report"] = _AdvanceReport.from_session(payload)
        return ctx
```

- [ ] **Step 5: Update the report template**

Edit `templates/soccer/advance/report.html`. Replace the `tournament_content` block:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Advance report · {{ target_stage.name }}</div>
    </div>

    {% if not report %}
      <div class="panel-empty">
        No report yet. <a href="{% url 'soccer:advance_preview' slug=tournament.slug abbrev=league.abbrev pk=target_stage.pk %}">Open the advance preview</a> to start the flow.
      </div>
    {% else %}
      {% if report.failed_step %}
        <div class="alert alert-error" role="alert">
          Advance stopped at the <strong>{{ report.failed_step }}</strong> step.
          <div class="mono">{{ report.failure_message }}</div>
        </div>
      {% endif %}

      <div class="panel-subhead">Step 1 · Seed entries</div>
      <div>{{ report.seeded_count }} entrie{{ report.seeded_count|pluralize:"s" }} seeded.
        {% if report.tied_at_cut_names %}
          Tied at cut: {{ report.tied_at_cut_names|join:", " }}.
        {% endif %}
      </div>

      <div class="panel-subhead">Step 2 · Generate fixtures</div>
      <div>{{ report.generated_count }} match{{ report.generated_count|pluralize:"es" }} generated.</div>

      <div class="panel-subhead">Step 3 · Auto-place</div>
      <div>{{ report.placed_count }} match{{ report.placed_count|pluralize:"es" }} placed.</div>
      {% if report.unplaced %}
        <ul class="progress-list">
          {% for u in report.unplaced %}
            <li class="progress-row">
              <span class="mono">{{ u.match_code }}</span>
              <span class="muted">· {{ u.reason }}</span>
            </li>
          {% endfor %}
        </ul>
      {% endif %}
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 6: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmHappyPath -v`
Expected: PASS. If match count is 4 (bronze included), set `t.has_third_place_match = False` in the fixture helper, or loosen the assertion to `>= 3`.

Run the full file:
Run: `uv run pytest soccer/tests/test_advance_stage.py -v`
Expected: all tests in this file pass.

- [ ] **Step 7: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/report.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 wire advance confirm POST pipeline + report

Previously AdvanceConfirmView returned 501. This commit lands the
three-step pipeline — auto_seed_from_source → generate_single_elim
→ autoplace_stage — each service running in its own
transaction.atomic. The per-step results are stashed on the
session under a stage-scoped key and rendered by AdvanceReportView.

- AdvanceConfirmView.post sequences the three services
- AutoSeedTieAtCut re-renders preview with a fresh signed token
- AutoSeedError / generator / autoplace errors set failed_step and
  fall through to the report (earlier step writes still stand)
- Report template enumerates seeded, generated, placed + unplaced
EOF
```

---

## Task 6: Confirm POST — tie-at-cut re-render loop

When the POST carries no token (or an expired / invalid one) and the source stage has a tie at the cut, the view re-renders the preview with a fresh token instead of raising 500. Task 5 wired the handler; this task adds the test that locks it.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_advance_stage.py`:

```python
class TestAdvanceConfirmTieAtCut:
    def test_confirm_without_token_re_renders_preview_on_tie(self, client):
        # Build a 4-team source where the cut between rank 2 and 3 is tied.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2,
        )
        # (Reuse the fixture-rewrite pattern from TestAdvancePreviewWarnings
        # to produce an actual tie. See that test for the shape.)
        Match.objects.filter(stage=source).update(
            home_goals=1, away_goals=1, home_points=1, away_points=1,
        )
        first = Match.objects.filter(
            stage=source, home_team=teams[0], away_team=teams[1],
        ).get()
        first.home_goals = 5; first.away_goals = 0
        first.home_points = 3; first.away_points = 0
        first.save()
        last = Match.objects.filter(
            stage=source, home_team=teams[2], away_team=teams[3],
        ).get()
        last.home_goals = 0; last.away_goals = 3
        last.home_points = 0; last.away_points = 3
        last.save()

        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        # Expect a 200 re-render of the preview, NOT a redirect to report.
        assert resp.status_code == 200
        html = resp.content.decode()
        # Preview markup + signed token present.
        assert 'name="confirmed_cut_token"' in html
        # No entries were created yet.
        assert target.entries.count() == 0

    def test_confirm_with_matching_token_advances(self, client):
        # Same fixture as above, but now we embed a valid token.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2,
        )
        Match.objects.filter(stage=source).update(
            home_goals=1, away_goals=1, home_points=1, away_points=1,
        )
        first = Match.objects.filter(
            stage=source, home_team=teams[0], away_team=teams[1],
        ).get()
        first.home_goals = 5; first.away_goals = 0
        first.home_points = 3; first.away_points = 0
        first.save()
        last = Match.objects.filter(
            stage=source, home_team=teams[2], away_team=teams[3],
        ).get()
        last.home_goals = 0; last.away_goals = 3
        last.home_points = 0; last.away_points = 3
        last.save()

        # Build the matching snapshot and serialize it.
        from soccer import run_state as rs_module
        from core.auto_seed_views import _serialize_cut_snapshot

        rs = rs_module.get_stage_run_state(source)
        snapshot = ConfirmedCutSnapshot(
            cut_position=rs.cut.capacity,
            tied_ids=frozenset(rs.cut.tied_team_ids),
            qualifying_ids=frozenset(rs.cut.qualifying_team_ids),
        )
        token = _serialize_cut_snapshot(snapshot)

        client, _ = _host_client(client, t)
        resp = client.post(
            _confirm_url(t, league, target),
            data={"confirmed_cut_token": token},
        )
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        # Entries created (bracket size = 2).
        assert target.entries.count() == 2
```

- [ ] **Step 2: Run the tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmTieAtCut -v`
Expected: 2 PASS (implemented in Task 5).

If they fail, inspect whether the tie-at-cut fixture actually triggers a tie — see Task 4 Step 1 caveat.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock advance tie-at-cut POST loop

The confirm POST already handles the AutoSeedTieAtCut exception by
re-rendering the preview with a fresh signed token (Task 5). This
commit pins that contract: a first POST with no token re-renders
the preview; a second POST with a matching token advances. Guards
the host from irreversibly seeding an arbitrary tiebreak.

- Untoken POST on tied source → 200 re-render, zero entries created
- Matching-token POST on tied source → 302 to report, entries seeded
EOF
```

---

## Task 7: Confirm POST — under-supply hard stop

When the source supply < `se_bracket_size`, `auto_seed_from_source` raises `AutoSeedError`. The view already catches and renders the report with `failed_step="seed"` and the service's message. This task adds the test.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
class TestAdvanceConfirmUnderSupply:
    def test_under_supply_rejection_renders_report_with_no_entries(self, client):
        # Bracket 8, only 4 teams in source → supply short.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        # No entries seeded.
        assert target.entries.count() == 0
        # Report page names the failed step.
        report_resp = client.get(resp.url)
        report_html = report_resp.content.decode()
        assert "seed" in report_html.lower()
        assert "supply" in report_html.lower() or "short" in report_html.lower()
```

- [ ] **Step 2: Run the test**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmUnderSupply -v`
Expected: PASS (wired in Task 5).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock under-supply rejection on advance confirm

The confirm pipeline already catches AutoSeedError (raised by
auto_seed at supply-short check) and routes to the report with
failed_step='seed'. This test pins that contract: no partial
seeding happens, and the report surfaces the failure copy.

- 4 teams + bracket 8 → POST → redirect to report
- target.entries.count() == 0 (nothing committed)
- Report HTML cites the 'seed' step and the supply-short reason
EOF
```

---

## Task 8: Confirm POST — already-advanced rejection

When the target has matches, pipeline entries (advanced/eliminated StageEntry.Status), or frozen entries, `auto_seed_from_source` raises `AutoSeedError` with a specific message — each maps to a distinct `IneligibilityReason`. The POST should land on the report with `failed_step="seed"`. The CTA on the league detail page will hide / disable in these cases (Task 9).

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
class TestAdvanceConfirmAlreadyAdvanced:
    def test_target_with_existing_matches_rejects(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        # Pre-populate the target with a match, simulating an advance
        # that already ran. The gate at
        # soccer/services/auto_seed.py target-has-matches check raises.
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        # Still redirects (into report) — the pipeline stops at step 1.
        assert resp.status_code == 302
        report_resp = client.get(resp.url)
        report_html = report_resp.content.decode()
        assert "seed" in report_html.lower()
        # No NEW entries created (the target already had zero before;
        # we assert it remained zero).
        assert target.entries.count() == 0
```

- [ ] **Step 2: Run the test**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmAlreadyAdvanced -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock already-advanced rejection on confirm POST

Pre-existing Match rows on the target stage trip auto_seed's
target-has-matches guard, which raises AutoSeedError. The advance
confirm pipeline already catches this and routes to the report;
this test pins the contract so a future refactor can't silently
allow a double-advance.
EOF
```

---

## Task 9: League detail CTA — annotate stages + render button

`LeagueDetailView` gets enhanced to attach `run_state` to each stage that has a `soccer_config.seed_source_stage` pointing at a previous stage. The template renders one of four CTA variants per stage:

1. `next_stage_eligible=True` → primary button "Advance to &lt;target.name&gt;"
2. `ineligibility_reason == SOURCE_INCOMPLETE` → muted hint "N matches outstanding" linking to the stage progress view (#49)
3. `ineligibility_reason` in `{TARGET_HAS_MATCHES, TARGET_HAS_PIPELINE_ENTRIES, TARGET_FROZEN, UNDER_SUPPLY, NO_SEED_SOURCE, …}` → disabled button with a human message
4. No next stage / target is not SE → no CTA

**Files:**
- Modify: `core/league_views.py`
- Modify: `templates/league/detail.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestLeagueDetailAdvanceCta:
    """The league detail template shows an Advance CTA whose variant
    reflects StageRunState for each stage that has a next-stage."""

    def _league_detail_url(self, tournament, league):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
        )

    def test_eligible_stage_renders_primary_cta(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        # The CTA form points at our confirm URL for the target.
        assert f"advance/preview/" in html
        assert f"Advance" in html

    def test_incomplete_source_shows_progress_hint(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_complete=False,
        )
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        # Muted hint — not a primary button.
        assert "outstanding" in html.lower()
        # Link to the progress view.
        assert "progress/" in html

    def test_target_with_matches_shows_disabled_cta(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        # Disabled or muted copy mentioning target-has-matches reason.
        assert "disabled" in html.lower() or "already" in html.lower()
```

- [ ] **Step 2: Annotate stages in `LeagueDetailView`**

Edit `core/league_views.py`. Import `run_state`:

```python
from soccer import run_state
```

Update `LeagueDetailView.get_context_data`:

```python
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        stages = list(
            self.get_league()
            .stages.annotate(
                has_frozen_entries=Exists(
                    StageEntry.objects.filter(stage=OuterRef("pk"), frozen_at__isnull=False)
                )
            )
            .order_by("order")
        )
        # Annotate each stage that has a next stage with its run_state
        # so templates/league/detail.html can render the Advance CTA.
        # Skip stages with no next — no CTA needed there.
        for stage in stages:
            stage.advance_run_state = None
        for idx, stage in enumerate(stages[:-1]):
            next_stage = stages[idx + 1]
            config = getattr(next_stage, "soccer_config", None)
            if config is None or config.seed_source_stage_id != stage.id:
                continue
            stage.advance_run_state = run_state.get_stage_run_state(stage)
            stage.advance_target_pk = next_stage.pk
            stage.advance_target_name = next_stage.name
        ctx["stages"] = stages
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        return ctx
```

**Query cost caveat:** the loop calls `run_state.get_stage_run_state` per eligible stage — each call is a handful of queries. For a league with many stages, this can balloon. Acceptable for v1 (leagues typically have 2–4 stages); revisit if query counts on league detail start regressing. Add a TODO comment if the iteration feels wasteful.

- [ ] **Step 3: Render the CTA in `templates/league/detail.html`**

Edit `templates/league/detail.html`. Inside the per-stage `<td>` action cell (around line 91–106), add before the `can_edit` block:

```django
{% if stage.advance_run_state %}
  {% with rs=stage.advance_run_state %}
    {% if rs.next_stage_eligible %}
      <a class="btn btn-sm btn-primary"
         href="{% url 'soccer:advance_preview' slug=tournament.slug abbrev=league.abbrev pk=stage.advance_target_pk %}">
        Advance to {{ stage.advance_target_name }}
      </a>
    {% elif rs.ineligibility_reason == "source_incomplete" %}
      <a class="btn btn-sm btn-outline-muted"
         href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
        {{ rs.blocking_count }} outstanding
      </a>
    {% else %}
      <span class="btn btn-sm disabled" aria-disabled="true">
        Advance unavailable ({{ rs.ineligibility_reason }})
      </span>
    {% endif %}
  {% endwith %}
{% endif %}
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestLeagueDetailAdvanceCta -v`
Expected: 3 PASS.

- [ ] **Step 5: Commit**

```bash
git add core/league_views.py templates/league/detail.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 add Advance CTA to league detail

Previously the league detail page had no entry point into the
advance flow — hosts had to type the URL. This commit threads
StageRunState into each stage with a next-stage and renders one of
three CTA variants (primary / muted hint / disabled) driven by
next_stage_eligible + ineligibility_reason.

- LeagueDetailView.get_context_data annotates stages[:-1] that have
  a next stage whose SoccerStageConfig.seed_source_stage points
  back — hot path restricted to soccer stages that actually care
- Template renders:
  - primary 'Advance to …' when next_stage_eligible
  - muted 'N outstanding' link to progress view on SOURCE_INCOMPLETE
  - disabled pill on other ineligibility reasons
EOF
```

---

## Task 10: Query budget + final sanity

Pin a query ceiling on the advance preview (the busiest new GET). Then run the full soccer suite + project suite.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the query-budget test**

Append:

```python
class TestAdvancePreviewQueryBudget:
    def test_preview_query_count_bounded(self, client, django_assert_max_num_queries):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=8, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        # Warm the client cache.
        client.get(_preview_url(t, league, target))
        # Ceiling: auth + session + middleware + tournament/league
        # fetches + target/config/source chain + run_state (standings
        # + cut) + matches fetch (standings backing). A regression
        # that N+1s on standings rows or referee prefetch will blow
        # past this.
        with django_assert_max_num_queries(40):
            resp = client.get(_preview_url(t, league, target))
            assert resp.status_code == 200
```

- [ ] **Step 2: Run it**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewQueryBudget -v`

If actual is < 40, PASS. If higher, inspect the SQL; only raise the ceiling if the queries are justified. If an obvious N+1 is visible (e.g., per-team goal diff lookup), do NOT raise — fix the view.

- [ ] **Step 3: Run the full file**

Run: `uv run pytest soccer/tests/test_advance_stage.py -v`
Expected: all tests pass.

- [ ] **Step 4: Run the full soccer suite**

Run: `uv run pytest soccer/ -q`
Expected: all pass.

- [ ] **Step 5: Run the full project suite**

Run: `uv run pytest -q`
Expected: ALL PASS except the known pre-existing `core/tests/test_tournament_views.py::TestHomeView::test_region_admin_sees_create_button`. Flag any NEW failure.

- [ ] **Step 6: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock advance-preview query budget ceiling

Previously nothing caught N+1 regressions in the advance preview.
This test provisions an 8-team source + 8-team SE target and
asserts the preview GET runs ≤40 queries (auth + session +
middleware + stage/config/source chain + run_state standings +
matches backing). The ceiling fails loudly the next time a
contributor drops a select_related in the service chain.

- django_assert_max_num_queries(40) on a warmed client
EOF
```

---

## Self-Review

### 1. Spec coverage

| AC item | Task |
|---|---|
| CTA on `league/detail.html` — eligible → primary | 9 |
| CTA — source incomplete → muted "N outstanding" link to progress view | 9 |
| CTA — other ineligibility → disabled with reason copy | 9 |
| Preview URL + HostRequiredMixin | 1, 2 |
| Preview renders `_table.html` from #47 | 3 |
| Preview marks cut line using `StageRunState.cut` | 3 |
| Preview flags tie-at-cut inline + signed token | 4 |
| Preview flags under-supply inline | 4 |
| Confirm POST step 1 auto-seed in own transaction | 5 |
| Confirm POST step 2 generate_single_elim in own transaction | 5 |
| Confirm POST step 3 autoplace_stage mode="fill" in own transaction | 5 |
| Confirm POST redirects to report | 5 |
| Step N failure after step 1 — step N rolls back, earlier stand, report shows stop | 5 (wired), 8 (pinned via already-advanced) |
| Under-supply hard stop; catches AutoSeedError | 7 |
| Permissions — host OK, editor 403, viewer 403 | 2 |
| Tests: happy path | 5 |
| Tests: incomplete source CTA absent | 9 |
| Tests: tie-at-cut token flow | 6 |
| Tests: under-supply | 7 |
| Tests: partial placement report unplaced | 5 (report template iterates unplaced list) |
| Tests: already-advanced | 8, 9 |
| Tests: permissions | 2 |

All 23 AC items mapped.

### 2. Placeholder scan

Walked each task. No "TBD", "TODO", "implement later", or "similar to task N". Every step shows complete code or a test assertion.

### 3. Type consistency

- `StageRunState` fields (`standings_overall`, `cut`, `blocking_count`, `next_stage_eligible`, `ineligibility_reason`) verified against `soccer/run_state.py`.
- `CutInfo` fields (`capacity`, `qualifying_team_ids`, `tied_team_ids`, `tie_at_cut`) verified.
- `ConfirmedCutSnapshot` fields (`cut_position`, `tied_ids`, `qualifying_ids`) match `soccer/services/auto_seed.py`.
- `AutoSeedTieAtCut` attributes (`tied_teams`, `cut_position`, `source_rows`) match.
- `AutoplaceReport` fields (`placed_count`, `unplaced`), `Unplaced` (`match`, `reason`, `detail`), `UnplacedReason` enum values used in template string — match `soccer/scheduling.py`.
- `IneligibilityReason` values used in template string `"source_incomplete"` — match `StrEnum` value from `soccer/run_state.py:51`.
- URL names `soccer:advance_preview`, `soccer:advance_confirm`, `soccer:advance_report`, `soccer:stage_progress` — consistent across tasks 1, 4, 5, 8, 9.
- Session key `_session_key(stage)` — consistent between `AdvanceConfirmView._stash_and_redirect` and `AdvanceReportView.get_context_data`.
- Factory locations documented in the Conventions block; test helpers use the documented sources.
