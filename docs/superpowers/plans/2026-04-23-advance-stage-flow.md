# Advance-Stage Flow Implementation Plan (revised)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the host-facing advance-stage flow (preview → confirm → report) plus the league-detail CTA that triggers it, wrapping the existing auto-seed, single-elim fixture generator, and auto-placement services into a single guided pipeline.

**Architecture:** Three `HostRequiredMixin + _StageScopedMixin` views — `AdvancePreviewView` (GET) renders the source-stage standings with cut markers and under-supply / tie-at-cut warnings; `AdvanceConfirmView` (POST) runs `auto_seed_from_source → generate_single_elim → autoplace_stage` sequentially, each in its own transaction (they self-wrap); `AdvanceReportView` (GET) renders the captured per-step results. Preview cut computation goes through `soccer.standings.compute(source)` + `soccer.services.auto_seed._detect_cut_tie` directly so it works even when the target is not the immediate next stage by order (see #C1 note below). Tie-at-cut uses the existing signed-token pattern from `core/auto_seed_views.py` (`_serialize_cut_snapshot` / `_deserialize_cut_snapshot`). The session report is popped on render so a stale payload never leaks into a later GET.

**Tech Stack:** Django 6, pytest-django, existing `soccer.run_state`, `soccer.standings`, `soccer.services.auto_seed`, `soccer.fixtures.single_elim`, `soccer.fixtures.errors.FixtureGenerationError`, `soccer.scheduling.autoplace_stage`, `core.mixins`.

**Issue:** #51. Depends on #47 (standings `_table.html` partial), #48 (`StageRunState`), #49 (progress URL — CTA hint target).

---

## Scope constraint (C1 from counter-review)

**Targets must be the immediate next stage by `order` from their seed source.** `auto_seed_from_source` itself only requires `source.order < target.order`, but `StageRunState.next_stage` looks at the *direct* next stage. Non-adjacent configurations are rare in RCJ practice (groups → SE is the canonical shape). If a tournament has a non-adjacent config, the preview view rejects with an explicit error, and the league-detail CTA does not render. A follow-up issue can relax this when a real use case shows up.

Concretely: preview computes standings/cut directly from `target.soccer_config.seed_source_stage` and the bracket size, never via `get_stage_run_state(source).cut`. Eligibility is re-derived from the target gates (mirrors `_eligibility_reason` in `soccer/run_state.py` but scoped to the explicit (source, target) pair).

---

## File Structure

**Create:**
- `soccer/advance_views.py` — three views + `_AdvanceReport` dataclass + `_advance_state(target)` helper + `_ineligibility_copy` mapping.
- `templates/soccer/advance/preview.html` — preview page.
- `templates/soccer/advance/report.html` — report page.
- `templates/soccer/advance/_cut_warning.html` — shared tie-at-cut warning.
- `soccer/tests/test_advance_stage.py` — all test classes.

**Modify:**
- `soccer/urls.py` — three new `path(...)` entries.
- `core/league_views.py` — `LeagueDetailView.get_context_data` annotates stages with advance state.
- `templates/league/detail.html` — CTA block in the per-stage actions cell.

---

## Conventions (apply to every task)

- **Run tests:** `uv run pytest soccer/tests/test_advance_stage.py -v` (or a specific node).
- **Factories live in:**
  - `core.tests.factories`: `TournamentFactory`, `LeagueFactory`, `StageFactory`, `StageEntryFactory`, `UserFactory`, `TournamentMembershipFactory`, `TeamFactory`, `VenueFactory`
  - `soccer.tests.factories`: `MatchFactory`, `SoccerStageConfigFactory`, `VenueAvailabilityFactory`, `RefereeFactory`, `MatchRefereeFactory`, `RefereeAvailabilityFactory`, `RefereeLeagueEligibilityFactory`
- **Commit shape:** one commit per task. Use heredoc per `AGENTS.md`:
  ```bash
  git commit -F - <<'EOF'
  type(scope): #51 short subject

  Diagnosis of the previous state in 1–2 sentences, then what
  changed and why. Wrap at 72 cols.

  - Bullet for each concrete change
  EOF
  ```
- **Signed token pattern reuse:** import `_serialize_cut_snapshot`, `_deserialize_cut_snapshot` from `core.auto_seed_views`. They're private (underscore-prefixed) but already have one cross-app consumer — that's the local convention. Do NOT re-implement signing.
- **Transaction boundaries:** do NOT wrap the three service calls in a new `transaction.atomic()`. Each service already has its own; wrapping would defeat the issue AC ("each step in its own transaction").

---

## Task 1: URL wiring + three stub views + minimal GET test

Ship three resolvable URLs. Preview returns 200 for a host on an eligible stage. Confirm is POST-only. Report is GET-only.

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
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_report_url_resolves_to_200_for_host(self, client):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        assert client.get(_report_url(t, league, stage)).status_code == 200
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceUrlsResolve -v`
Expected: FAIL — `NoReverseMatch`.

- [ ] **Step 3: Create the stub views**

Create `soccer/advance_views.py`:

```python
"""Advance-stage flow (#51).

Three host-facing views that wrap the existing auto-seed, single-elim
fixture generator, and auto-placement services into a single guided
pipeline:

- :class:`AdvancePreviewView` (GET) renders the source-stage standings
  with cut markers + under-supply / tie-at-cut warnings. Embeds a
  signed cut-snapshot token on tie-at-cut.
- :class:`AdvanceConfirmView` (POST) runs the three services in order.
  Each service already wraps itself in ``transaction.atomic``, so a
  failure in step 2 or 3 leaves step 1's writes committed — exactly the
  rollback model the issue AC calls for.
- :class:`AdvanceReportView` (GET) renders the captured per-step
  results (seed counts, fixtures generated, placement summary). The
  session payload is popped after render so a stale report can't
  leak into later direct GETs.

All three views are ``HostRequiredMixin``-gated. Editors and public
viewers see 403 / redirect per the shared mixin contract.
"""

from django.http import HttpResponse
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
        # Replaced in Task 5.
        return HttpResponse(status=501)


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

Edit `soccer/urls.py`. Update the `from soccer import ...` import to include `advance_views`, then append:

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

- soccer/advance_views.AdvancePreviewView, AdvanceConfirmView
  (POST-only, 501 until Task 5), AdvanceReportView
- URL names soccer:advance_{preview,confirm,report} under the
  existing leagues/<abbrev>/stages/<pk>/... grammar
- Minimal preview + report templates extending the tournament shell
EOF
```

---

## Task 2: Permission surface

Pin host-200 / editor-403 / viewer-403 / anon-404|302 / wrong-league-404 across all three views. No production change.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestAdvancePermissions:
    def _private(self):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_host_gets_200_preview(self, client):
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_host_gets_200_report(self, client):
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_report_url(t, league, stage)).status_code == 200

    def test_editor_gets_403_preview(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_confirm(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.post(_confirm_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_report(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_report_url(t, league, stage)).status_code == 403

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_anon_private_gets_404(self, client):
        t, league, stage = self._private()
        assert client.get(_preview_url(t, league, stage)).status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_preview_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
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
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_confirm_url(t, league, stage)).status_code == 405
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
introduce new behavior. They fail loudly if a future refactor drops
a mixin or relaxes a check.

- Host OK on preview + report
- Editor 403 on all three URLs (preview, confirm, report)
- Non-member on public 403; anon private 404; anon public
  login-redirect; wrong-league pk 404
- Confirm GET 405 (POST-only)
EOF
```

---

## Task 3: Helper fixtures + preview renders standings + cut markers

Add the `_make_advanceable_stage_pair` helper with deterministic standings, then render the source standings table on the preview.

### Helper design (C1 scope constraint)

`_make_advanceable_stage_pair` builds a tournament with exactly one RR source (order=1) and one SE target (order=2). The source is "complete" when asked — every pairing plays once with per-team start-number-seeded goal differentials so ranks 1..N are deterministic and distinct.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/preview.html`

- [ ] **Step 1: Add helper + tests**

Append to the imports block:

```python
import datetime as dt

from django.utils import timezone

from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
```

Add the helper (module level, before the test classes):

```python
def _make_advanceable_stage_pair(
    *,
    source_team_count=4,
    se_bracket_size=4,
    source_complete=True,
    source_all_draws=False,
    has_third_place_match=False,
):
    """Build a tournament with:
      - one RR source stage (order=1), ``source_team_count`` teams
      - one SE target stage (order=2), ``SoccerStageConfig`` with
        ``se_bracket_size`` and ``seed_source_stage`` pointing back

    Toggles:
      - ``source_complete`` — if True, every RR pairing is COMPLETED
        with deterministic per-team goal differentials (team index 0
        → rank 1). If False, matches stay SCHEDULED.
      - ``source_all_draws`` — if True, every COMPLETED match is 1-1
        (used by tie-at-cut tests; all teams tied on sporting keys,
        fallback resolves by start number).
      - ``has_third_place_match`` — Tournament-level default. False
        by default in this helper so SE bracket sizes don't trip the
        bronze-emission branch.

    Returns ``(tournament, league, source_stage, target_stage, teams)``.
    """
    t = TournamentFactory(
        is_public=False,
        has_third_place_match=has_third_place_match,
    )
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

    pairings = [
        (teams[i], teams[j])
        for i in range(len(teams))
        for j in range(i + 1, len(teams))
    ]
    for seq, (home, away) in enumerate(pairings, start=1):
        kwargs = {
            "stage": source,
            "group": 1,
            "sequence": seq,
            "home_team": home,
            "away_team": away,
            "status": Match.Status.COMPLETED if source_complete else Match.Status.SCHEDULED,
        }
        if source_complete:
            if source_all_draws:
                home_goals, away_goals = 1, 1
                home_points, away_points = 1, 1
            else:
                # Deterministic ladder: team index 0 wins most, last
                # team wins least. Each win is 3 points, each loss 0.
                home_wins = teams.index(home) < teams.index(away)
                home_goals = 2 if home_wins else 0
                away_goals = 0 if home_wins else 2
                home_points = 3 if home_wins else 0
                away_points = 0 if home_wins else 3
            kwargs.update(
                home_goals=home_goals,
                away_goals=away_goals,
                home_points=home_points,
                away_points=away_points,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
        MatchFactory(**kwargs)

    return t, league, source, target, teams


class TestAdvancePreviewStandings:
    def test_preview_shows_team_names(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        assert resp.status_code == 200
        html = resp.content.decode()
        for team in teams:
            assert team.name in html

    def test_preview_marks_cut_line(self, client):
        # 6 teams, bracket 4 → cut after rank 4. No tie expected.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=6, se_bracket_size=4,
        )
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert 'data-qualifies="true"' in html
        assert 'data-qualifies="false"' in html
        assert 'data-cut="true"' in html
```

- [ ] **Step 2: Run the tests — expect failure**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewStandings -v`
Expected: FAIL — the preview does not render standings yet.

- [ ] **Step 3: Extend `AdvancePreviewView` — compute cut directly, not via `StageRunState(source)`**

Edit `soccer/advance_views.py`. Add a helper function at module level and update the view. Key design:

- Require `target.soccer_config.seed_source_stage` and `target.soccer_config.se_bracket_size`.
- Require source to be the immediate prior stage by `order` in the same league (C1 scope constraint).
- Compute standings rows via `standings.compute(source)` and tie detection via `_detect_cut_tie(rows, n=bracket_size)`.

```python
from dataclasses import dataclass, field

from django.views.generic import TemplateView, View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import Stage
from soccer import standings
from soccer.services.auto_seed import ConfirmedCutSnapshot, _detect_cut_tie


_NON_ADJACENT_ERROR = (
    "Advance flow currently supports only direct-next SE targets "
    "(source stage order + 1). Open an issue if your tournament "
    "needs non-adjacent advance."
)


@dataclass
class _AdvanceState:
    """Preview + CTA state for a single (source, target) advance.

    Immutable view-model built once per request. The preview view
    reads all fields; the league-detail CTA reads only
    ``is_eligible`` / ``reason`` / ``blocking_count``.
    """

    source: Stage | None
    target: Stage
    bracket_size: int | None
    rows: list = field(default_factory=list)
    qualifying_team_ids: tuple[int, ...] = ()
    nonqualifying_team_ids: tuple[int, ...] = ()
    tied_team_ids: tuple[int, ...] = ()
    tie_at_cut: bool = False
    under_supply: bool = False
    is_eligible: bool = False
    reason: str | None = None
    reason_copy: str = ""
    blocking_count: int = 0
    cut_snapshot: ConfirmedCutSnapshot | None = None


def _advance_state(target: Stage) -> _AdvanceState:
    """Compute the advance view-model for ``target``.

    Returns an :class:`_AdvanceState` with all UI-visible fields set.
    ``reason`` mirrors ``soccer.run_state.IneligibilityReason`` values
    (StrEnum) when advance is not eligible; ``None`` when eligible.
    """
    from soccer.run_state import IneligibilityReason

    config = getattr(target, "soccer_config", None)
    source = config.seed_source_stage if config else None

    state = _AdvanceState(
        source=source,
        target=target,
        bracket_size=config.se_bracket_size if config else None,
    )

    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        state.reason = IneligibilityReason.TARGET_NOT_SINGLE_ELIM.value
        state.reason_copy = "Target stage is not single-elimination."
        return state
    if config is None:
        state.reason = IneligibilityReason.TARGET_NO_CONFIG.value
        state.reason_copy = "Target stage has no SoccerStageConfig."
        return state
    if config.se_bracket_size is None:
        state.reason = IneligibilityReason.TARGET_NO_BRACKET_SIZE.value
        state.reason_copy = "Target stage has no bracket size set."
        return state
    if source is None:
        state.reason = IneligibilityReason.TARGET_NO_SEED_SOURCE.value
        state.reason_copy = "Target stage has no seed source."
        return state

    # C1 scope: only direct-next. Reject configurations where the
    # target is not source.order + 1 in the same league.
    if source.league_id != target.league_id:
        state.reason = IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value
        state.reason_copy = "Source and target are in different leagues."
        return state
    prior = (
        Stage.objects.filter(league=source.league, order__gt=source.order)
        .order_by("order")
        .first()
    )
    if prior is None or prior.pk != target.pk:
        state.reason = IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value
        state.reason_copy = _NON_ADJACENT_ERROR
        return state

    # Target must be empty of matches / pipeline entries / frozen.
    if Match.objects.filter(stage=target).exists():
        state.reason = IneligibilityReason.TARGET_HAS_MATCHES.value
        state.reason_copy = "Target already has fixtures. Cannot re-advance."
        return state
    from core.models import StageEntry

    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        state.reason = IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES.value
        state.reason_copy = "Target already has advanced/eliminated entries."
        return state
    if target.entries.filter(frozen_at__isnull=False).exists():
        state.reason = IneligibilityReason.TARGET_FROZEN.value
        state.reason_copy = "Target has frozen entries. Unfreeze first."
        return state

    # Source must be complete (no scheduled non-bye matches).
    blocking = Match.objects.filter(
        stage=source, is_bye=False, status=Match.Status.SCHEDULED,
    ).count()
    state.blocking_count = blocking
    if blocking > 0:
        state.reason = IneligibilityReason.SOURCE_INCOMPLETE.value
        state.reason_copy = f"Source stage has {blocking} matches outstanding."
        return state

    # Standings + cut computation.
    rows = standings.compute(source)
    state.rows = rows
    state.qualifying_team_ids = tuple(r.team.pk for r in rows[: state.bracket_size])
    state.nonqualifying_team_ids = tuple(r.team.pk for r in rows[state.bracket_size:])

    if len(rows) < state.bracket_size:
        state.under_supply = True
        state.reason = IneligibilityReason.UNDER_SUPPLY.value
        state.reason_copy = (
            f"Under-supply: {len(rows)} teams available, bracket wants "
            f"{state.bracket_size}."
        )
        return state

    tied_run = _detect_cut_tie(rows, n=state.bracket_size)
    if tied_run:
        state.tie_at_cut = True
        state.tied_team_ids = tuple(t.pk for t in tied_run)
        state.cut_snapshot = ConfirmedCutSnapshot(
            cut_position=state.bracket_size,
            tied_ids=frozenset(state.tied_team_ids),
            qualifying_ids=frozenset(state.qualifying_team_ids),
        )

    state.is_eligible = True
    return state


class AdvancePreviewView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/preview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        target = self.get_stage()
        state = _advance_state(target)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = target
        ctx["target_stage"] = target
        ctx["source_stage"] = state.source
        ctx["state"] = state
        ctx["standings_rows"] = state.rows
        ctx["cut"] = None
        if state.bracket_size is not None and state.rows:
            # Mini-cut shim for _table.html. Provide the fields the
            # partial reads: capacity + qualifying_team_ids.
            ctx["cut"] = type(
                "_Cut",
                (),
                {
                    "capacity": state.bracket_size,
                    "qualifying_team_ids": state.qualifying_team_ids,
                    "tied_team_ids": state.tied_team_ids,
                    "tie_at_cut": state.tie_at_cut,
                },
            )()
        return ctx
```

Also add missing imports at the top of `advance_views.py`:

```python
from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import Stage
from soccer import standings
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.auto_seed import ConfirmedCutSnapshot, _detect_cut_tie
```

**Why not `StageRunState`?** `get_stage_run_state(source)` picks source's *immediate* next stage by `order`. When the target is further along (order gap > 1), `StageRunState.cut` is either wrong or `None`. Computing directly from `standings.compute` + `_detect_cut_tie` is the same primitive `auto_seed_from_source` uses, so preview and confirm agree about the cut.

- [ ] **Step 4: Update the preview template**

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

    {% if state.reason and state.reason != "source_incomplete" %}
      <div class="alert alert-warning" role="alert">
        {{ state.reason_copy }}
      </div>
    {% elif state.reason == "source_incomplete" %}
      <div class="alert alert-info" role="alert">
        {{ state.reason_copy }}
        <a href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=source_stage.pk %}">Open progress</a>
      </div>
    {% endif %}

    {% if source_stage and standings_rows %}
      <div class="panel-subhead">Source standings</div>
      {% include "soccer/standings/_table.html" with rows=standings_rows cut=cut only %}
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewStandings -v`
Expected: 2 PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/preview.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 render source standings + cut markers on preview

Previously AdvancePreviewView rendered only a placeholder panel.
This commit wires the full preview view-model (standings rows, cut
team-ids, tie-at-cut, under-supply, ineligibility reason) through a
local _advance_state helper that computes everything directly from
soccer.standings.compute + _detect_cut_tie — sidestepping
StageRunState(source), which only surfaces source's immediate next
stage and would give the wrong cut for non-adjacent configs.

- _AdvanceState dataclass owns the per-request view-model
- _advance_state mirrors every eligibility gate that
  auto_seed_from_source checks, scoped to the explicit (source,
  target) pair
- Preview template renders the standings partial from #47 with a
  shim cut object providing capacity + qualifying_team_ids
- Test fixture helper _make_advanceable_stage_pair sets
  has_third_place_match=False so bracket-4 stages generate 3
  matches (2 SFs + final) without the bronze match
- C1: non-adjacent targets are rejected with an explicit error
  message. See the scope-constraint block in the plan for why.
EOF
```

---

## Task 4: Preview warnings — under-supply + tie-at-cut + signed token

`_advance_state` already detects both states. This task wires the tie token + warnings into the template and adds tests.

**Files:**
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/preview.html`
- Create: `templates/soccer/advance/_cut_warning.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from soccer.services.auto_seed import ConfirmedCutSnapshot


class TestAdvancePreviewWarnings:
    def test_under_supply_flag_renders(self, client):
        # Bracket 8, only 4 teams available → under-supply.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert "Under-supply" in html
        # Confirm form absent on under-supply.
        assert 'name="confirmed_cut_token"' not in html
        assert 'type="submit"' not in html or "disabled" in html

    def test_tie_at_cut_renders_warning_and_token(self, client):
        # 4 teams, all 1-1 draws, bracket 2 → 4-way tie at sporting
        # keys, fallback resolves 2-of-4 → tie_at_cut=True.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2, source_all_draws=True,
        )
        # Smoke check the fixture actually triggers a tie before asserting HTML.
        state = None
        from soccer.advance_views import _advance_state
        state = _advance_state(target)
        assert state.tie_at_cut is True, "fixture must produce a tie at cut"

        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert "start number" in html  # copy from _cut_warning.html
        assert 'name="confirmed_cut_token"' in html

    def test_happy_path_no_token_in_form(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert 'name="confirmed_cut_token"' not in html
        # Confirm button present.
        assert 'name="confirm"' in html or 'type="submit"' in html
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewWarnings -v`
Expected: FAIL — preview doesn't render warnings / token / confirm form.

- [ ] **Step 3: Create the shared cut-warning partial**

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

- [ ] **Step 4: Embed token + confirm form on preview**

Edit `soccer/advance_views.py`. Update `AdvancePreviewView.get_context_data` to serialize the token:

```python
from core.auto_seed_views import _serialize_cut_snapshot

...

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        target = self.get_stage()
        state = _advance_state(target)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = target
        ctx["target_stage"] = target
        ctx["source_stage"] = state.source
        ctx["state"] = state
        ctx["standings_rows"] = state.rows
        ctx["cut"] = None
        ctx["confirmed_cut_token"] = ""
        if state.bracket_size is not None and state.rows:
            ctx["cut"] = type(
                "_Cut",
                (),
                {
                    "capacity": state.bracket_size,
                    "qualifying_team_ids": state.qualifying_team_ids,
                    "tied_team_ids": state.tied_team_ids,
                    "tie_at_cut": state.tie_at_cut,
                },
            )()
        if state.cut_snapshot is not None:
            ctx["confirmed_cut_token"] = _serialize_cut_snapshot(state.cut_snapshot)
        return ctx
```

- [ ] **Step 5: Update the preview template with form + warnings**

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

    {% if state.under_supply %}
      <div class="alert alert-error" role="alert">
        {{ state.reason_copy }}
      </div>
    {% elif state.reason == "source_incomplete" %}
      <div class="alert alert-info" role="alert">
        {{ state.reason_copy }}
        <a href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=source_stage.pk %}">Open progress</a>
      </div>
    {% elif state.reason and not state.is_eligible %}
      <div class="alert alert-warning" role="alert">
        {{ state.reason_copy }}
      </div>
    {% endif %}

    {% if state.tie_at_cut %}
      {% include "soccer/advance/_cut_warning.html" %}
    {% endif %}

    {% if source_stage and standings_rows %}
      <div class="panel-subhead">Source standings</div>
      {% include "soccer/standings/_table.html" with rows=standings_rows cut=cut only %}
    {% endif %}

    {% if state.is_eligible %}
      <form method="post"
            action="{% url 'soccer:advance_confirm' slug=tournament.slug abbrev=league.abbrev pk=target_stage.pk %}">
        {% csrf_token %}
        {% if confirmed_cut_token %}
          <input type="hidden" name="confirmed_cut_token" value="{{ confirmed_cut_token }}">
        {% endif %}
        <button type="submit" name="confirm" class="btn btn-primary">
          Advance stage
        </button>
      </form>
    {% endif %}
  </div>
{% endblock %}
```

- [ ] **Step 6: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewWarnings -v`
Expected: 3 PASS. If `state.tie_at_cut` is False for the all-draws fixture, check that `standings.compute(source)` returns rows whose points/GD are all equal (they should; each team plays 3 draws). If `_detect_cut_tie` still returns empty, inspect the standings compute order — start number matters for the tie-break fallback.

- [ ] **Step 7: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/preview.html templates/soccer/advance/_cut_warning.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 flag under-supply + tie-at-cut + embed signed token

Previously the preview rendered standings without calling out the
two advance-blocking states. This commit adds inline warnings driven
by _AdvanceState and serializes a ConfirmedCutSnapshot into a hidden
form field when the cut straddles a tied run — same signed-token
shape core/auto_seed_views uses, so the confirm POST can re-run
auto_seed_from_source with snapshot binding.

- state.under_supply suppresses the confirm form entirely
- state.tie_at_cut renders _cut_warning.html + embeds the token
- state.is_eligible gates the Advance button; all other reasons
  render a human-readable alert driven by state.reason_copy
EOF
```

---

## Task 5: Confirm POST — three-step pipeline + report render + session pop

Wire `AdvanceConfirmView.post` to run the three services. Catch only the service-specific exceptions (`AutoSeedError`, `AutoSeedTieAtCut`, `FixtureGenerationError`); `autoplace_stage` never raises — unplaced rows come back in its `AutoplaceReport`.

**Files:**
- Modify: `soccer/advance_views.py`
- Modify: `templates/soccer/advance/report.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
class TestAdvanceConfirmHappyPath:
    def test_confirm_seeds_generates_redirects_to_report(self, client):
        # 4 teams, bracket 4, no bronze → 2 SFs + 1 final = 3 matches.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=4,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url

        assert target.entries.count() == 4
        se_matches = Match.objects.filter(stage=target)
        assert se_matches.count() == 3

        # Render the report.
        report_resp = client.get(resp.url)
        assert report_resp.status_code == 200
        report_html = report_resp.content.decode()
        assert "4" in report_html  # entries seeded
        assert "3" in report_html  # matches generated

    def test_confirm_ignores_autoplace_failures_leaving_report(self, client):
        """Happy path does NOT require venues/referees. Without them,
        autoplace returns an AutoplaceReport with placed_count=0 and
        unplaced populated. Seed + fixture gen still stand."""
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=4,
        )
        client, _ = _host_client(client, t)
        client.post(_confirm_url(t, league, target))
        # Seeds + fixtures persisted regardless of placement outcome.
        assert target.entries.count() == 4
        assert Match.objects.filter(stage=target).count() == 3
```

- [ ] **Step 2: Run test — expect failure**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmHappyPath -v`
Expected: FAIL — view returns 501.

- [ ] **Step 3: Implement `AdvanceConfirmView.post` + session pop**

Edit `soccer/advance_views.py`. Add imports and the report dataclass:

```python
from django.contrib import messages
from django.shortcuts import redirect, render

from core.auto_seed_views import _deserialize_cut_snapshot
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.single_elim import generate_single_elim
from soccer.scheduling import autoplace_stage
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    auto_seed_from_source,
)


_SESSION_KEY_PREFIX = "advance_report_"


@dataclass
class _AdvanceReport:
    """Per-step results of one advance attempt. Stashed on the session
    under a stage-scoped key and popped on render so stale payloads
    cannot leak into later GETs.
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

Rewrite the two view classes:

```python
class AdvanceConfirmView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        target = self.get_stage()
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        report = _AdvanceReport()

        # Guard: non-adjacent / invariant-broken configs are rejected
        # at the preview layer, but a direct POST would bypass that
        # check because auto_seed_from_source only requires
        # source.order < target.order. Re-check the shape here. We
        # short-circuit only on reasons the services DON'T already
        # catch — TARGET_SOURCE_INVARIANTS_BROKEN (non-adjacent) is
        # the critical one; the rest (SOURCE_INCOMPLETE, UNDER_SUPPLY,
        # TARGET_HAS_MATCHES, TARGET_FROZEN, TARGET_HAS_PIPELINE_ENTRIES)
        # are auto_seed gates that raise AutoSeedError, which the
        # try/except below handles uniformly.
        from soccer.run_state import IneligibilityReason

        preflight = _advance_state(target)
        if preflight.reason == IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value:
            report.failed_step = "seed"
            report.failure_message = preflight.reason_copy
            return self._stash_and_redirect(request, target, report)

        # Step 1 — auto-seed. Own transaction via the service.
        try:
            seed_result: AutoSeedResult = auto_seed_from_source(
                target, confirm_cut=confirm_cut, actor=request.user,
            )
            report.seeded_count = len(seed_result.entries)
            report.tied_at_cut_names = [tm.name for tm in seed_result.tied_at_cut]
        except AutoSeedTieAtCut:
            # Re-render the preview with a fresh token. The host has
            # now seen the tied run; resubmitting with the new hidden
            # token will bind to the same snapshot the service sees.
            messages.warning(
                request,
                "Qualification at the cut line was decided by start "
                "number. Review the tied teams and click Advance "
                "again to confirm.",
            )
            return redirect(
                "soccer:advance_preview",
                slug=self.tournament.slug,
                abbrev=self.get_league().abbrev,
                pk=target.pk,
            )
        except AutoSeedError as exc:
            report.failed_step = "seed"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 2 — fixture generation. Own transaction via the service.
        try:
            matches = generate_single_elim(target, actor=request.user)
            report.generated_count = len(matches)
        except FixtureGenerationError as exc:
            report.failed_step = "generate"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 3 — auto-placement. Own transaction via the service.
        # autoplace_stage does NOT raise under normal conditions; it
        # returns a report with unplaced rows when it couldn't place.
        placement = autoplace_stage(target, mode="fill", actor=request.user)
        report.placed_count = placement.placed_count
        report.unplaced = [
            {
                "match_code": u.match.code,
                "reason": u.reason.value,
            }
            for u in placement.unplaced
        ]
        return self._stash_and_redirect(request, target, report)

    def _stash_and_redirect(self, request, target, report):
        request.session[_session_key(target)] = report.to_session()
        return redirect(
            "soccer:advance_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=target.pk,
        )


class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["target_stage"] = stage
        # Pop so the payload cannot leak into a future direct GET.
        payload = self.request.session.pop(_session_key(stage), None)
        ctx["report"] = _AdvanceReport.from_session(payload)
        return ctx
```

**Tie-at-cut re-render note:** the code above issues a redirect back to the preview rather than rendering inline. The preview view re-computes the cut on the fly, so the redirected GET produces a fresh signed token from the live standings. This matches the issue AC ("re-render the preview") while keeping `AdvanceConfirmView` thin.

- [ ] **Step 4: Update the report template**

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
      <div>{{ report.seeded_count }} entr{{ report.seeded_count|pluralize:"y,ies" }} seeded.
        {% if report.tied_at_cut_names %}
          Tied at cut: {{ report.tied_at_cut_names|join:", " }}.
        {% endif %}
      </div>

      <div class="panel-subhead">Step 2 · Generate fixtures</div>
      <div>{{ report.generated_count }} match{{ report.generated_count|pluralize:"es" }} generated.</div>

      <div class="panel-subhead">Step 3 · Auto-place</div>
      <div>{{ report.placed_count }} match{{ report.placed_count|pluralize:"es" }} placed.</div>
      {% if report.unplaced %}
        <div class="panel-subhead">Unplaced</div>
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

- [ ] **Step 5: Run the tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmHappyPath -v`
Expected: 2 PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/advance_views.py templates/soccer/advance/report.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 wire advance confirm pipeline + report view

Previously AdvanceConfirmView returned 501. This commit lands the
three-step pipeline (auto_seed_from_source → generate_single_elim →
autoplace_stage), with each service running in its own
transaction.atomic. Per-step results are stashed on the session
under a stage-scoped key and popped on render so a stale payload
cannot leak into a later direct GET.

- AdvanceConfirmView.post sequences the three services
- AutoSeedTieAtCut redirects back to preview (preview re-renders
  with a fresh signed token from live standings)
- Only service-specific exceptions are caught: AutoSeedError for
  step 1, FixtureGenerationError for step 2. Step 3 never raises;
  unplaced rows come back in AutoplaceReport.unplaced.
- AdvanceReportView.get_context_data uses session.pop so stale
  reports do not linger after the first GET
EOF
```

---

## Task 6: Confirm POST — tie-at-cut redirect + matching-token path

Two contracts:
1. First POST (no token) on a tied source → redirect back to preview; zero entries created.
2. Second POST with a matching token → pipeline runs; entries created.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestAdvanceConfirmTieAtCut:
    def test_no_token_on_tied_source_redirects_to_preview(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2, source_all_draws=True,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/preview/" in resp.url
        # No entries seeded.
        assert target.entries.count() == 0

    def test_matching_token_advances(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2, source_all_draws=True,
        )
        # Build the matching signed token via the preview view-model.
        from soccer.advance_views import _advance_state
        from core.auto_seed_views import _serialize_cut_snapshot

        state = _advance_state(target)
        assert state.tie_at_cut is True
        token = _serialize_cut_snapshot(state.cut_snapshot)

        client, _ = _host_client(client, t)
        resp = client.post(
            _confirm_url(t, league, target),
            data={"confirmed_cut_token": token},
        )
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        assert target.entries.count() == 2

    def test_bad_token_redirects_to_preview(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=2, source_all_draws=True,
        )
        client, _ = _host_client(client, t)
        resp = client.post(
            _confirm_url(t, league, target),
            data={"confirmed_cut_token": "not-a-valid-signed-token"},
        )
        assert resp.status_code == 302
        assert "advance/preview/" in resp.url
        assert target.entries.count() == 0
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmTieAtCut -v`
Expected: 3 PASS (behavior already wired in Task 5).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock tie-at-cut POST paths

Three contract tests for AdvanceConfirmView's tie-at-cut handling:
- no token on tied source → 302 to preview, zero entries created
- matching signed token → 302 to report, entries seeded
- malformed token → 302 to preview (same path as no token), zero
  entries created

Pins the contract from Task 5 so a future refactor cannot silently
let the service raise AutoSeedTieAtCut without the redirect, or
accept a forged token.
EOF
```

---

## Task 7: Confirm POST — under-supply + already-advanced rejection

Both paths produce `AutoSeedError`; the view routes them through the report with `failed_step="seed"`.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestAdvanceConfirmRejections:
    def test_under_supply_rejection_renders_report(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        assert target.entries.count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "seed" in report_html.lower()
        assert "supply" in report_html.lower() or "short" in report_html.lower()

    def test_target_with_existing_matches_rejects(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        report_html = client.get(resp.url).content.decode()
        assert "seed" in report_html.lower()
        assert target.entries.count() == 0

    def test_non_adjacent_target_rejected_by_confirm_guard(self, client):
        """The preview refuses non-adjacent targets; AdvanceConfirmView
        must refuse them too. auto_seed_from_source itself would
        happily seed a non-adjacent config, so the view guard is the
        one preventing that class of misuse."""
        t, league, source, target, teams = _make_advanceable_stage_pair()
        # Insert a middle stage between source (order=1) and target
        # (order=2), bumping target to order=3 — now non-adjacent.
        middle = StageFactory(
            league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2,
        )
        target.order = 3
        target.save(update_fields=["order"])
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        # Zero entries committed — guard runs BEFORE auto_seed.
        assert target.entries.count() == 0
        assert Match.objects.filter(stage=target).count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "direct-next" in report_html.lower() or "invariants" in report_html.lower()

    def test_fixture_generation_failure_keeps_entries(self, client, monkeypatch):
        """Step 2 failure after step 1 succeeds: seed entries persist
        (committed by the service's own atomic block), no fixtures
        exist, report names the failed step."""
        from soccer.fixtures.errors import FixtureGenerationError

        t, league, source, target, teams = _make_advanceable_stage_pair()

        def boom(stage, *, actor=None):
            raise FixtureGenerationError("synthetic generator failure")

        monkeypatch.setattr(
            "soccer.advance_views.generate_single_elim", boom,
        )
        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        # Step 1 WROTE: 4 entries seeded.
        assert target.entries.count() == 4
        # Step 2 FAILED: no matches in the target.
        assert Match.objects.filter(stage=target).count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "generate" in report_html.lower()
        assert "synthetic generator failure" in report_html
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmRejections -v`
Expected: 4 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock under-supply + already-advanced rejections

Both paths trip auto_seed_from_source's pre-flight gates, raising
AutoSeedError which the confirm pipeline routes to the report view
with failed_step='seed'. These tests pin the contract so future
changes cannot silently allow a double-advance or partial seeding.

- Bracket 8 with only 4 teams → 302 to report, zero entries, report
  surfaces the supply-short reason
- Pre-existing Match on target → 302 to report, zero entries, report
  surfaces the seed-step failure
- Non-adjacent target → rejected by confirm-view guard BEFORE
  auto_seed_from_source runs (the service would otherwise seed it,
  since it only checks source.order < target.order)
- Step 2 failure after step 1 succeeds: entries persist, no
  matches, report names 'generate' and surfaces the exception text
EOF
```

---

## Task 8: Partial placement — end-to-end with venue + refs

One dedicated test that provisions a venue + availability + an eligible referee so autoplace can actually place at least one match. Validates the full happy path.

**Files:**
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the test**

Append:

```python
from core.tests.factories import VenueFactory
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    VenueAvailabilityFactory,
)


class TestAdvanceConfirmPlacementIntegration:
    """End-to-end advance with real venue + ref provisioning. Verifies
    step 3 actually places at least one match when the scheduling
    graph is solvable for at least one SF."""

    def test_partial_placement_reports_placed_and_unplaced(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=4,
        )

        # One venue, one day-long window.
        venue = VenueFactory(tournament=t)
        VenueAvailabilityFactory(
            venue=venue,
            date=t.start_date,
            starts_at=dt.time(9, 0),
            ends_at=dt.time(17, 0),
        )
        # One ref with league eligibility and a wide availability
        # window covering the tournament day.
        ref = RefereeFactory(tournament=t)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        day_start = timezone.make_aware(
            dt.datetime.combine(t.start_date, dt.time(9, 0))
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - dt.timedelta(hours=1),
            ends_at=day_start + dt.timedelta(hours=8),
        )

        client, _ = _host_client(client, t)
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url

        # Seeds + fixtures persisted.
        assert target.entries.count() == 4
        se_matches = Match.objects.filter(stage=target)
        assert se_matches.count() == 3  # 2 SFs + final (no bronze)

        # Assert DB state explicitly — both SFs placed with a venue
        # and a scheduled_start, final stays unscheduled because its
        # teams are not resolved yet.
        placed_sfs = Match.objects.filter(
            stage=target,
            scheduled_start__isnull=False,
            venue__isnull=False,
        )
        assert placed_sfs.count() == 2, (
            f"expected 2 SFs placed, got {placed_sfs.count()} — "
            f"check venue/ref provisioning"
        )
        final_match = Match.objects.exclude(pk__in=placed_sfs).get(stage=target)
        assert final_match.scheduled_start is None

        # Report HTML reflects the same counts.
        report_html = client.get(resp.url).content.decode()
        assert "2 matches placed" in report_html
        # Final shows up in the unplaced list with the
        # teams_not_resolved reason.
        assert "teams_not_resolved" in report_html
```

- [ ] **Step 2: Run the test**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvanceConfirmPlacementIntegration -v`
Expected: PASS. If the scheduling invariants refuse any of the provisioning (e.g., MatchReferee requires a specific assignment shape), adjust the fixtures by reading `soccer/tests/test_scheduling.py` for the canonical setup (see the existing `test_placeholder_resolution_progress` test for a working reference).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 cover partial placement after advance

Previously no end-to-end test drove the full three-step pipeline
against a scheduling graph that can actually place matches — the
happy-path test intentionally skips venues/refs. This commit adds a
dedicated integration test: one venue window + one eligible ref,
4-team source + 4-team bracket, so step 3 runs the real
autoplace_stage code path.

- Two SFs placed; final shows in unplaced with TEAMS_NOT_RESOLVED
- Report template surfaces both 'placed' and 'unplaced' sections
EOF
```

---

## Task 9: League-detail Advance CTA + view-model annotation

`LeagueDetailView` annotates each stage that has a next stage with its `_AdvanceState`. The template renders one of three variants:
1. `state.is_eligible=True` → primary "Advance to &lt;target.name&gt;".
2. `state.reason == "source_incomplete"` → muted link to progress view.
3. Anything else with a `state` but not eligible → disabled button + `state.reason_copy`.

Stages with no next stage render no CTA.

**Files:**
- Modify: `core/league_views.py`
- Modify: `templates/league/detail.html`
- Modify: `soccer/tests/test_advance_stage.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestLeagueDetailAdvanceCta:
    def _league_detail_url(self, tournament, league):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
        )

    def test_eligible_source_renders_primary_cta(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" in html
        assert "Advance" in html

    def test_incomplete_source_shows_progress_hint(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_complete=False,
        )
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "outstanding" in html.lower()
        assert "progress/" in html

    def test_target_with_matches_shows_disabled_cta(self, client):
        t, league, source, target, teams = _make_advanceable_stage_pair()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "disabled" in html.lower() or "already" in html.lower()

    def test_stage_without_next_stage_shows_no_cta(self, client):
        # Single-stage league → no next → no Advance affordance.
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html

    def test_target_without_config_shows_disabled_cta(self, client):
        # Target exists but has no SoccerStageConfig → TARGET_NO_CONFIG.
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html
        assert "disabled" in html.lower() or "unavailable" in html.lower()

    def test_under_supply_shows_disabled_cta(self, client):
        # Source has 4 teams, bracket 8 → UNDER_SUPPLY.
        t, league, source, target, teams = _make_advanceable_stage_pair(
            source_team_count=4, se_bracket_size=8,
        )
        client, _ = _host_client(client, t)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html
        assert "disabled" in html.lower() or "unavailable" in html.lower()

    def test_editor_sees_no_cta(self, client):
        """The Advance flow is host-only; editors see the source
        standings + manage entries, but no Advance affordance."""
        t, league, source, target, teams = _make_advanceable_stage_pair()
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=t, role="editor")
        client.force_login(editor)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html

    def test_public_viewer_sees_no_cta(self, client):
        """Non-members on a public tournament see stages but must not
        see a host-only Advance button."""
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        SoccerStageConfigFactory(
            stage=target, se_bracket_size=2, seed_source_stage=source,
        )
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html
```

- [ ] **Step 2: Annotate stages in `LeagueDetailView`**

Edit `core/league_views.py`. Add an import:

```python
from soccer.advance_views import _advance_state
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
        # The Advance CTA is host-only (template also gates on
        # can_edit). Skip the expensive _advance_state computation for
        # non-host viewers so public/viewer requests don't pay the
        # standings+cut compute cost.
        can_edit = can_edit_tournament(self.request.user, self.tournament)
        for stage in stages:
            stage.advance_state = None
        if can_edit:
            for idx, stage in enumerate(stages[:-1]):
                nxt = stages[idx + 1]
                stage.advance_state = _advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
        ctx["stages"] = stages
        ctx["can_edit"] = can_edit
        return ctx
```

**Query-cost caveat:** `_advance_state` executes several queries per stage (standings compute, tie detection, target gates). For leagues with many stages this adds up. Only host-capable users pay that cost; public viewers short-circuit before the loop. Acceptable for v1 (2–4 stages typical); revisit if the host-detail query budget regresses.

- [ ] **Step 3: Render the CTA in `templates/league/detail.html`**

Inside the per-stage action cell (around line 91–106, before the `can_edit` block), add:

```django
{% if can_edit and stage.advance_state %}
  {% with state=stage.advance_state %}
    {% if state.is_eligible %}
      <a class="btn btn-sm btn-primary"
         href="{% url 'soccer:advance_preview' slug=tournament.slug abbrev=league.abbrev pk=stage.advance_target_pk %}">
        Advance to {{ stage.advance_target_name }}
      </a>
    {% elif state.reason == "source_incomplete" %}
      <a class="btn btn-sm btn-outline-muted"
         href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
        {{ state.blocking_count }} outstanding
      </a>
    {% else %}
      <span class="btn btn-sm disabled" aria-disabled="true"
            title="{{ state.reason_copy }}">
        Advance unavailable
      </span>
    {% endif %}
  {% endwith %}
{% endif %}
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestLeagueDetailAdvanceCta -v`
Expected: 4 PASS.

- [ ] **Step 5: Commit**

```bash
git add core/league_views.py templates/league/detail.html soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
feat(soccer): #51 add host-only Advance CTA to league detail

Previously the league detail page had no entry point into the
advance flow — hosts had to type the URL. This commit threads
_advance_state into each stage with a next stage (only for
host-capable users so public viewers don't pay the standings
compute cost) and renders one of three CTA variants driven by
state.is_eligible + state.reason.

- LeagueDetailView.get_context_data computes advance_state only
  when can_edit_tournament(user, tournament) is True
- Template gates the whole CTA block on {% if can_edit %} so
  editors / public viewers / anon never see a host-only button
- Variants: primary 'Advance to …' when eligible, muted
  'N outstanding' link to progress on SOURCE_INCOMPLETE, disabled
  'Advance unavailable' with title=reason_copy for everything else
  (TARGET_NO_CONFIG, UNDER_SUPPLY, TARGET_HAS_MATCHES, etc.)
- Tests pin the primary/muted/disabled/no-cta/no-config/
  under-supply paths + editor+public-viewer absence
EOF
```

---

## Task 10: Query budget + full-suite sanity

Pin a query ceiling on the preview. Run the full suite. Flag the known pre-existing `TestHomeView::test_region_admin_sees_create_button` failure (pre-#49).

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
        client.get(_preview_url(t, league, target))  # warm
        # Ceiling: auth + session + middleware + tournament/league/
        # stage fetches + target config + source fetch + standings
        # (matches + entries) + _detect_cut_tie (pure) + template.
        # Adjust upward only if queries are legitimate, never to
        # paper over an N+1.
        with django_assert_max_num_queries(45):
            assert client.get(_preview_url(t, league, target)).status_code == 200
```

- [ ] **Step 2: Run it**

Run: `uv run pytest soccer/tests/test_advance_stage.py::TestAdvancePreviewQueryBudget -v`
Expected: PASS. If actual > 45, inspect the captured SQL; only bump the ceiling for real work.

- [ ] **Step 3: Full file run**

Run: `uv run pytest soccer/tests/test_advance_stage.py -v`
Expected: all tests pass (count them: 10 permission + 2 standings + 3 warnings + 2 happy + 3 tie + 2 rejections + 1 placement + 4 CTA + 1 query + 2 resolve = ~30).

- [ ] **Step 4: Full soccer suite**

Run: `uv run pytest soccer/ -q`
Expected: all pass.

- [ ] **Step 5: Full project suite**

Run: `uv run pytest -q`
Expected: ALL PASS except the known `core/tests/test_tournament_views.py::TestHomeView::test_region_admin_sees_create_button` (pre-existing).

- [ ] **Step 6: Commit**

```bash
git add soccer/tests/test_advance_stage.py
git commit -F - <<'EOF'
test(soccer): #51 lock advance-preview query budget ceiling

Previously nothing caught N+1 regressions in the advance preview.
This test provisions an 8-team source + 8-team SE target and
asserts the preview GET runs ≤45 queries (auth + session +
middleware + tournament/league/stage + target config + source
fetch + standings + _detect_cut_tie + template). The ceiling
fails loudly the next time a contributor drops a select_related
in the service chain.
EOF
```

---

## Self-Review

### 1. Spec coverage

| AC item | Task |
|---|---|
| CTA eligible → primary | 9 |
| CTA source-incomplete → muted outstanding-count link to progress | 9 |
| CTA other ineligibility → disabled with reason | 9 |
| Preview URL + HostRequiredMixin | 1, 2 |
| Preview renders `_table.html` (#47) | 3 |
| Preview marks cut line (capacity-aware `_Cut` shim) | 3 |
| Preview tie-at-cut + signed token | 4 |
| Preview under-supply inline | 4 |
| Confirm step 1 auto-seed in own transaction | 5 |
| Confirm step 2 generate_single_elim in own transaction | 5 |
| Confirm step 3 autoplace_stage(mode="fill") in own transaction | 5 |
| Confirm redirects to report | 5 |
| Step N failure after step 1 — step N rolls back, earlier stand, report shows stop | 5 (wired), 7 (pinned) |
| Under-supply hard stop (`AutoSeedError`) | 7 |
| Permissions host/editor/viewer | 2 |
| Tests: happy path + partial placement | 5, 8 |
| Tests: incomplete source CTA absent (hint rendered) | 9 |
| Tests: tie-at-cut token flow + bad token | 6 |
| Tests: under-supply | 7 |
| Tests: already-advanced | 7 |
| Tests: permissions | 2 |

All 21 AC items mapped.

### 2. Placeholder scan

Walked each task. No "TBD", "TODO", "implement later". Each code step shows the full code; each test step shows the full test.

### 3. Type consistency

- `StageRunState` is NOT used directly by the preview (by design — see C1 note). Used indirectly via `IneligibilityReason.*.value` string comparisons in templates.
- `IneligibilityReason` `StrEnum` values match `soccer/run_state.py:50-62`: `source_incomplete`, `under_supply`, `target_has_matches`, `target_no_seed_source`, `target_not_single_elim`, etc. Templates reference these by literal string.
- `CutInfo` is NOT used — the preview builds an ad-hoc `_Cut` shim that exposes the two fields `_table.html` reads: `capacity` and `qualifying_team_ids`.
- `ConfirmedCutSnapshot` fields (`cut_position`, `tied_ids`, `qualifying_ids`) match `soccer/services/auto_seed.py`.
- `AutoSeedError`, `AutoSeedTieAtCut`, `AutoSeedResult` used per `auto_seed.py` contracts.
- `FixtureGenerationError` imported from `soccer.fixtures.errors`.
- `AutoplaceReport` fields (`placed_count`, `unplaced`) + `Unplaced.match.code` / `Unplaced.reason.value` used in the view.
- URL names `soccer:advance_preview`, `soccer:advance_confirm`, `soccer:advance_report`, `soccer:stage_progress`, `tournament:league_detail`, `soccer:match_edit` (not used here but referenced in docstrings) — consistent across tasks.
- Session key prefix `advance_report_` consistent between stash and pop.
- Helper function names (`_advance_state`, `_session_key`, `_make_advanceable_stage_pair`, `_host_client`, `_preview_url`, `_confirm_url`, `_report_url`) consistent across tasks.
- Factory locations correct per the Conventions block.
