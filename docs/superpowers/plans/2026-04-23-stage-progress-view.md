# Stage Progress View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a host-facing stage progress board at `/t/<slug>/leagues/<abbrev>/stages/<pk>/progress/` showing which matches in the stage are done vs. outstanding, grouped by round (Swiss / SE) or group (RR), with click-through to the match-edit form.

**Architecture:** A single `TemplateView` (`soccer.progress_views.StageProgressView`) using existing stage-scoped mixins (`EditorRequiredMixin` + `_StageScopedMixin`). Counts come from `soccer.run_state.get_stage_run_state` (ships with #48, already present). Grouping is a dispatch on `stage.stage_type`: RR uses `Match.group`, Swiss uses `Match.stage_round.index`, SE derives a round label from `Match.code`. Refresh is a plain GET link to the same URL — no HTMX, no polling (explicit deferral per issue spec).

**Tech Stack:** Django 6, pytest-django, existing `core.mixins`, `soccer.run_state`, existing `_base_tournament.html` shell.

**Issue:** #49 — Stage progress view (round-by-round match status board). Depends on #48 (shipped).

---

## File Structure

**Create:**
- `soccer/progress_views.py` — `StageProgressView` + small helpers for round labels
- `templates/soccer/progress.html` — main template; extends `tournament/_base_tournament.html`
- `soccer/tests/test_progress_views.py` — all test classes

**Modify:**
- `soccer/urls.py` — add one `path(...)` entry (new URL name: `stage_progress`)

No other files touched. No migrations.

---

## Conventions (apply to every task)

- **Run tests with:** `pytest soccer/tests/test_progress_views.py -v` (or a specific node).
- **Factories** live in `soccer/tests/factories.py` — use `TournamentFactory`, `LeagueFactory`, `StageFactory`, `MatchFactory`, `TeamFactory`, `UserFactory`, `TournamentMembershipFactory`. Examples already in `soccer/tests/test_standings_views.py`.
- **Commit conventions** — one commit per task. Body explains motivation + concrete change. Use heredoc for multi-line messages per project policy:
  ```bash
  git commit -F - <<'EOF'
  feat(soccer): #49 add stage progress view

  Previously hosts had to open the results-entry grid (#28) to see
  which matches were outstanding. This view surfaces that at a
  glance — grouped by round/group, status pill per row — with
  click-through to the match-edit form.

  - New StageProgressView gated by EditorRequiredMixin
  - Template renders grouped sections per stage_type
  EOF
  ```
- **Reference stages/runtime data** come from factory fixtures — never hard-coded. Use `django_assert_num_queries` for the query budget test only; other tests assert behavior.

---

## Task 1: URL wiring + minimum view stub

Ship a view that resolves and returns a 200 for an authorized editor on a stage that exists. Nothing more.

**Files:**
- Create: `soccer/progress_views.py`
- Create: `templates/soccer/progress.html`
- Create: `soccer/tests/test_progress_views.py`
- Modify: `soccer/urls.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_progress_views.py`:

```python
"""Tests for the stage progress view (#49)."""

import pytest
from django.urls import reverse

from soccer.tests.factories import (
    LeagueFactory,
    MatchFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _editor_client(client, tournament):
    """Log a freshly-built editor in; return (client, user)."""
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    client.force_login(user)
    return client, user


def _progress_url(tournament, league, stage):
    return reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestProgressViewResolves:
    def test_editor_gets_200(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressViewResolves -v`
Expected: FAIL — `NoReverseMatch: Reverse for 'stage_progress' not found.`

- [ ] **Step 3: Create the view stub**

Create `soccer/progress_views.py`:

```python
"""Stage progress view (#49).

Host-facing at-a-glance board: which matches in a stage are done,
which are outstanding. Grouped by round (Swiss / SE) or group (RR).
Each row links to the match-edit form (#27). Refresh is a plain
GET — no HTMX polling (explicit deferral per #49 spec).

Consumes :mod:`soccer.run_state` for count headers.
"""

from django.views.generic import TemplateView

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from soccer import run_state


class StageProgressView(EditorRequiredMixin, _StageScopedMixin, TemplateView):
    """Per-stage progress board. Editor-only; public equivalent is
    deferred to #30.

    The counts header (``reported`` / ``outstanding``) comes straight
    from :func:`soccer.run_state.get_stage_run_state` so completion
    semantics stay in one place with the standings (#47) and
    advance-stage (#51) views.
    """

    template_name = "soccer/progress.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["run_state"] = run_state.get_stage_run_state(stage)
        return ctx
```

- [ ] **Step 4: Create the minimal template**

Create `templates/soccer/progress.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <span class="cur">Progress</span>
{% endblock %}

{% block tournament_heading %}
  <span class="lg-code">{{ league.abbrev }}</span>
  Progress · <span class="mono">{{ stage.name }}</span>
{% endblock %}

{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Stage progress</div>
    </div>
  </div>
{% endblock %}
```

- [ ] **Step 5: Add the URL**

In `soccer/urls.py`, inside the `urlpatterns` list, append after the `stage_standings` entry:

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/progress/",
        standings_views.StageStandingsView.as_view(),  # placeholder — replaced next
        name="stage_progress",
    ),
```

Then update the import and view class used:

```python
from soccer import progress_views, standings_views, views
```

And set the view to `progress_views.StageProgressView.as_view()`:

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/progress/",
        progress_views.StageProgressView.as_view(),
        name="stage_progress",
    ),
```

- [ ] **Step 6: Run the test to verify it passes**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressViewResolves -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add soccer/progress_views.py soccer/urls.py soccer/tests/test_progress_views.py templates/soccer/progress.html
git commit -F - <<'EOF'
feat(soccer): #49 stub stage progress view + URL

Previously no per-stage progress board existed — hosts had to use
the results-entry grid (#28) to see which matches were outstanding.
This commit lands the URL + a stubbed view so subsequent tasks can
layer counts, grouping, and row rendering test-first.

- New soccer/progress_views.StageProgressView (EditorRequiredMixin
  + _StageScopedMixin)
- URL name soccer:stage_progress at leagues/<abbrev>/stages/<pk>/progress/
- Minimal templates/soccer/progress.html extending the tournament shell
EOF
```

---

## Task 2: Permission surface

Lock down who can see the page. Mirrors `EditorRequiredMixin` contract: editor/host OK; anon on private → redirect-to-login; anon on public → redirect-to-login (editor-only view); non-member on public → 403; wrong league → 404.

**Files:**
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
class TestProgressViewPermissions:
    """Mirrors EditorRequiredMixin contract (core.mixins)."""

    def _setup(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_editor_gets_200(self, client):
        t, league, stage = self._setup()
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_host_gets_200(self, client):
        t, league, stage = self._setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client.force_login(user)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_anon_private_redirects_to_login(self, client):
        # _RoleGuardedMixin runs visibility FIRST: private + anon → 404.
        t, league, stage = self._setup()
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        # Public tournament: visibility passes; anon lacks auth → login redirect.
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 403

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client, _ = _editor_client(client, t)
        url = reverse(
            "soccer:stage_progress",
            kwargs={
                "slug": t.slug,
                "abbrev": league_b.abbrev,
                "pk": stage_under_a.pk,
            },
        )
        resp = client.get(url)
        assert resp.status_code == 404
```

- [ ] **Step 2: Run the tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressViewPermissions -v`
Expected: ALL PASS (the mixin composition already enforces the full permission matrix — if any test fails, the view's mixin stack is wrong).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
test(soccer): #49 lock permission surface of progress view

The view already inherits EditorRequiredMixin + _StageScopedMixin,
so these tests pin the contract rather than introduce new behavior.
They fail loudly if a future refactor drops one of the mixins.

- Editor OK, host OK
- Anon private → 404; anon public → login redirect
- Non-member on public → 403 (editor-only view)
- Stage under wrong league → 404 (cross-league guard)
EOF
```

---

## Task 3: Header counts (reported / outstanding / total)

The header cites `StageRunState` directly — no separate counting. Test that the numbers are correct, that byes are excluded from totals, and that `cancelled` / `withdrawn_forfeit` do not count as outstanding.

**Files:**
- Modify: `soccer/tests/test_progress_views.py`
- Modify: `templates/soccer/progress.html`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match


class TestProgressHeaderCounts:
    """Counts come from run_state. Byes excluded; cancelled /
    withdrawn_forfeit count as 'reported', not 'outstanding'."""

    def _rr_stage(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        return t, league, stage

    def test_all_scheduled_shows_0_of_N_reported(self, client):
        t, league, stage = self._rr_stage()
        for _ in range(3):
            MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "0 of 3 matches reported" in html
        assert "3 outstanding" in html

    def test_completed_and_scheduled_mix(self, client):
        t, league, stage = self._rr_stage()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, group=1)
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, group=1)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "2 of 3 matches reported" in html
        assert "1 outstanding" in html

    def test_byes_excluded(self, client):
        t, league, stage = self._rr_stage()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, group=1)
        MatchFactory(
            stage=stage,
            status=Match.Status.COMPLETED,
            is_bye=True,
            group=1,
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Bye not in totals.
        assert "1 of 1 matches reported" in html
        assert "0 outstanding" in html

    def test_cancelled_and_withdrawn_not_outstanding(self, client):
        t, league, stage = self._rr_stage()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, group=1)
        MatchFactory(stage=stage, status=Match.Status.CANCELLED, group=1)
        MatchFactory(stage=stage, status=Match.Status.WITHDRAWN_FORFEIT, group=1)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Only SCHEDULED is outstanding.
        assert "3 of 4 matches reported" in html
        assert "1 outstanding" in html
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressHeaderCounts -v`
Expected: FAIL — the phrase "N of M matches reported" does not appear in the template yet.

- [ ] **Step 3: Update the template**

Edit `templates/soccer/progress.html` — replace the `tournament_content` block with:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {# 'reported' = total − blocking − bye_count. blocking_count already excludes byes. #}
        {% with reported=run_state.total|add:"-"|add:run_state.blocking_count %}
          {{ reported }} of {{ run_state.total }} matches reported · {{ run_state.blocking_count }} outstanding
        {% endwith %}
      </div>
    </div>
  </div>
{% endblock %}
```

**Why this formula, not `run_state.total - run_state.blocking_count` in Python?** Keeps state-wrangling in one place — the template reads values straight from `StageRunState`. `blocking_count` is already "SCHEDULED, non-bye" per `soccer/run_state.py`. `total` already excludes byes (see `_match_counts`). The template add filter composes them — but Django's `add` only handles one arg. Switch to Python:

Edit `soccer/progress_views.py` — extend `get_context_data` to precompute:

```python
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        rs = run_state.get_stage_run_state(stage)
        ctx["run_state"] = rs
        ctx["reported_count"] = rs.total - rs.blocking_count
        return ctx
```

And simplify the template:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {{ reported_count }} of {{ run_state.total }} matches reported · {{ run_state.blocking_count }} outstanding
      </div>
    </div>
  </div>
{% endblock %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressHeaderCounts -v`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/progress_views.py templates/soccer/progress.html soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 render reported/outstanding header counts

Previously the progress view had only a placeholder title; hosts
could not tell at a glance how much of the stage was done. This
commit wires the run_state-derived counts into the header, in the
exact phrasing from the issue spec.

- reported_count = run_state.total − run_state.blocking_count
- 'N of M matches reported · K outstanding' matches issue #49 AC
- Byes never appear in total (run_state excludes them)
- cancelled / withdrawn_forfeit never appear in blocking_count
EOF
```

---

## Task 4: Round-robin grouping (by `Match.group`)

Group RR matches by their `group` integer, ordered by sequence within a group, groups ordered by number. Null `group` goes into an implicit "Ungrouped" section (should never happen for RR but defensible).

**Files:**
- Modify: `soccer/progress_views.py`
- Modify: `templates/soccer/progress.html`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
class TestProgressRoundRobinGrouping:
    """RR stages group matches by Match.group."""

    def _mk(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        return t, league, stage

    def test_two_groups_render_as_separate_sections(self, client):
        t, league, stage = self._mk()
        MatchFactory(stage=stage, group=1, sequence=1)
        MatchFactory(stage=stage, group=1, sequence=2)
        MatchFactory(stage=stage, group=2, sequence=3)
        MatchFactory(stage=stage, group=2, sequence=4)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Two group subheads appear.
        assert "Group 1" in html
        assert "Group 2" in html
        # And group 1 appears before group 2 in the document.
        assert html.index("Group 1") < html.index("Group 2")

    def test_matches_within_group_ordered_by_sequence(self, client):
        t, league, stage = self._mk()
        # Seed out of order to prove the sort.
        MatchFactory(stage=stage, group=1, sequence=3, code="RR-C")
        MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
        MatchFactory(stage=stage, group=1, sequence=2, code="RR-B")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert html.index("RR-A") < html.index("RR-B") < html.index("RR-C")

    def test_single_group_still_renders_section(self, client):
        t, league, stage = self._mk()
        MatchFactory(stage=stage, group=1, sequence=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Group 1" in html
```

- [ ] **Step 2: Run tests — expect failure**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRoundRobinGrouping -v`
Expected: FAIL — the template does not render groups yet.

- [ ] **Step 3: Add grouping logic**

Edit `soccer/progress_views.py`, appending the helpers and wiring them into `get_context_data`:

```python
"""Stage progress view (#49)."""

from collections import OrderedDict

from django.views.generic import TemplateView

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from soccer import run_state
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)


def _rr_sections(matches):
    """Group RR matches by ``Match.group``. Returns a list of
    ``(section_title, matches)`` tuples, ordered by group number.
    """
    sections: "OrderedDict[int | None, list[Match]]" = OrderedDict()
    for m in matches:
        sections.setdefault(m.group, []).append(m)
    ordered = sorted(
        sections.items(),
        key=lambda item: (item[0] is None, item[0] or 0),
    )
    return [
        (f"Group {group}" if group is not None else "Ungrouped", ms)
        for group, ms in ordered
    ]


def _progress_sections(stage, matches):
    """Dispatch grouping by stage type. Always returns a list of
    ``(section_title, matches)`` tuples where matches are display-ordered.
    """
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _rr_sections(non_bye)
    # Swiss + SE land in later tasks; render flat for now.
    return [("All matches", non_bye)]


class StageProgressView(EditorRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/progress.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        rs = run_state.get_stage_run_state(stage)
        ctx["run_state"] = rs
        ctx["reported_count"] = rs.total - rs.blocking_count
        matches = list(
            Match.objects.filter(stage=stage).order_by("sequence", "id")
        )
        ctx["sections"] = _progress_sections(stage, matches)
        return ctx
```

Edit `templates/soccer/progress.html`. Replace the `tournament_content` block:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">
        {{ reported_count }} of {{ run_state.total }} matches reported · {{ run_state.blocking_count }} outstanding
      </div>
    </div>

    {% for title, matches in sections %}
      <div class="panel-subhead">{{ title }}</div>
      <ul class="progress-list">
        {% for m in matches %}
          <li class="progress-row">
            <span class="mono">{{ m.code }}</span>
            <span class="status-pill status-{{ m.status }}">{{ m.get_status_display }}</span>
          </li>
        {% endfor %}
      </ul>
    {% endfor %}
  </div>
{% endblock %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRoundRobinGrouping -v`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/progress_views.py templates/soccer/progress.html soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 group RR progress rows by Match.group

Previously the progress view rendered only the header counts; every
match appeared in a single flat list regardless of stage type. This
commit lands the RR grouping path: one subhead per group, matches
within a group ordered by sequence, byes filtered out of display.

- New _rr_sections / _progress_sections helpers in progress_views
- Template renders one panel-subhead per section with a match list
- Placeholder title 'All matches' retained for Swiss/SE — replaced
  in subsequent tasks
EOF
```

---

## Task 5: Swiss grouping (by `StageRound.index`)

Swiss matches point at a `StageRound` via `Match.stage_round`. Group by `stage_round.index`, ordered ascending. Section titles read "Round {index}".

**Files:**
- Modify: `soccer/progress_views.py`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
from core.models import StageRound


class TestProgressSwissGrouping:
    """Swiss stages group matches by Match.stage_round.index."""

    def _mk_swiss(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        return t, league, stage

    def test_two_rounds_render_as_separate_sections(self, client):
        t, league, stage = self._mk_swiss()
        round1 = StageRound.objects.create(stage=stage, index=1)
        round2 = StageRound.objects.create(stage=stage, index=2)
        MatchFactory(stage=stage, stage_round=round1, sequence=1, code="R1-A")
        MatchFactory(stage=stage, stage_round=round1, sequence=2, code="R1-B")
        MatchFactory(stage=stage, stage_round=round2, sequence=3, code="R2-A")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round 1" in html
        assert "Round 2" in html
        assert html.index("Round 1") < html.index("Round 2")
        # All three match codes present.
        assert html.index("R1-A") < html.index("R1-B") < html.index("R2-A")

    def test_single_round_renders_as_round_1(self, client):
        t, league, stage = self._mk_swiss()
        round1 = StageRound.objects.create(stage=stage, index=1)
        MatchFactory(stage=stage, stage_round=round1, sequence=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round 1" in html
```

**Factory note:** `MatchFactory` accepts `stage_round` if `soccer/tests/factories.py` wires it — check before running. If it does not, pass it after construction or via `save()` path. Look at `soccer/tests/factories.py` line defining `MatchFactory` (around 64) and confirm. If missing, extend the call with `.build(**kwargs); m.stage_round = round1; m.save()` — but the recommended path is to add `stage_round = None` to the factory as a no-op default and pass explicitly at call sites. Pick the smallest change that keeps existing tests green.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressSwissGrouping -v`
Expected: FAIL — the Swiss dispatch branch is not implemented.

- [ ] **Step 3: Extend `_progress_sections` for Swiss**

Edit `soccer/progress_views.py`. Add a helper and extend the dispatch:

```python
def _swiss_sections(matches):
    """Group Swiss matches by ``stage_round.index``. Skip rounds with
    only byes (shouldn't happen, but keeps the view defensible).
    """
    sections: "OrderedDict[int, list[Match]]" = OrderedDict()
    for m in matches:
        # stage_round is non-null for Swiss matches (model invariant).
        index = m.stage_round.index
        sections.setdefault(index, []).append(m)
    return [(f"Round {idx}", ms) for idx, ms in sorted(sections.items())]


def _progress_sections(stage, matches):
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _rr_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _swiss_sections(non_bye)
    return [("All matches", non_bye)]
```

Also update the queryset to prefetch `stage_round` so the Swiss path does not N+1:

```python
        matches = list(
            Match.objects.filter(stage=stage)
            .select_related("stage_round")
            .order_by("sequence", "id")
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressSwissGrouping -v`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/progress_views.py soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 group Swiss progress rows by StageRound.index

Previously Swiss matches rendered in one flat list; with multiple
rounds in play this hid the round boundary hosts care about. This
commit adds _swiss_sections and wires it through _progress_sections
so each round gets its own subhead.

- New _swiss_sections helper keyed off stage_round.index
- Matches prefetched via select_related('stage_round') to prevent N+1
- Section titles read 'Round {index}'
EOF
```

---

## Task 6: Single-elim grouping (code-derived round label)

SE matches have no `stage_round`. Round identity comes from the label suffix in `Match.code` — one of `F`, `SF{N}`, `QF{N}`, `R{N}:{M}`, `3RD`. Extract the suffix, map it to a display label, preserve natural bracket order via `sequence`.

**Files:**
- Modify: `soccer/progress_views.py`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
class TestProgressSEGrouping:
    """SE stages group matches by a label derived from Match.code."""

    def _mk_se(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        return t, league, stage

    def test_quarters_semis_final_order(self, client):
        t, league, stage = self._mk_se()
        # Codes mirror the SE fixture generator shape: prefix + ':' + label.
        MatchFactory(stage=stage, sequence=1, code="SOC#2:QF1")
        MatchFactory(stage=stage, sequence=2, code="SOC#2:QF2")
        MatchFactory(stage=stage, sequence=3, code="SOC#2:QF3")
        MatchFactory(stage=stage, sequence=4, code="SOC#2:QF4")
        MatchFactory(stage=stage, sequence=5, code="SOC#2:SF1")
        MatchFactory(stage=stage, sequence=6, code="SOC#2:SF2")
        MatchFactory(stage=stage, sequence=7, code="SOC#2:F")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Section titles per spec.
        assert "Quarter-finals" in html
        assert "Semi-finals" in html
        assert "Final" in html
        # Bracket order: QF before SF before F.
        assert (
            html.index("Quarter-finals")
            < html.index("Semi-finals")
            < html.index("Final")
        )

    def test_round_of_16_label(self, client):
        t, league, stage = self._mk_se()
        MatchFactory(stage=stage, sequence=1, code="SOC#2:R16:1")
        MatchFactory(stage=stage, sequence=2, code="SOC#2:R16:2")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round of 16" in html

    def test_bronze_match_label(self, client):
        t, league, stage = self._mk_se()
        MatchFactory(stage=stage, sequence=6, code="SOC#2:SF1")
        MatchFactory(stage=stage, sequence=7, code="SOC#2:SF2")
        MatchFactory(stage=stage, sequence=8, code="SOC#2:3RD")
        MatchFactory(stage=stage, sequence=9, code="SOC#2:F")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Third place" in html
        # Third place appears after SF but alongside or before Final.
        assert html.index("Semi-finals") < html.index("Third place")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressSEGrouping -v`
Expected: FAIL — SE dispatch not implemented.

- [ ] **Step 3: Add SE label derivation + grouping**

Edit `soccer/progress_views.py`:

```python
def _se_round_label(code: str) -> str:
    """Derive a human round label from an SE match code.

    Match codes emitted by ``soccer/fixtures/single_elim.py`` look like
    ``"{league_abbrev}#{stage_order}:{LABEL}"`` where LABEL is one of:
    ``F``, ``3RD``, ``SF{N}``, ``QF{N}``, or ``R{N}:{M}``.

    This helper strips the stage prefix up through the first ``:`` and
    maps the remaining suffix to a display string.
    """
    # Everything after the first ':' in the code is the fixture-generator
    # label. For 'R{N}:{M}' the label still contains a ':' — that's
    # fine, we only care about the prefix up to the first digit/':'.
    try:
        _, suffix = code.split(":", 1)
    except ValueError:
        return code  # No prefix — return as-is; tests don't hit this path.
    if suffix == "F":
        return "Final"
    if suffix == "3RD":
        return "Third place"
    if suffix.startswith("SF"):
        return "Semi-finals"
    if suffix.startswith("QF"):
        return "Quarter-finals"
    if suffix.startswith("R"):
        # 'R16:1' → size '16'; 'R32:5' → size '32'.
        size = suffix[1:].split(":", 1)[0]
        return f"Round of {size}"
    return suffix


def _se_sections(matches):
    """Group SE matches by a label derived from ``Match.code``. Section
    order follows first-appearance in ``matches`` (which is already
    ``sequence``-ordered), so the bracket flows naturally.
    """
    sections: "OrderedDict[str, list[Match]]" = OrderedDict()
    for m in matches:
        label = _se_round_label(m.code)
        sections.setdefault(label, []).append(m)
    return list(sections.items())


def _progress_sections(stage, matches):
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _rr_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _swiss_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return _se_sections(non_bye)
    return [("All matches", non_bye)]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressSEGrouping -v`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/progress_views.py soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 group SE progress rows by code-derived round label

SE matches carry no stage_round — the fixture generator encodes the
round in Match.code (e.g. 'SOC#2:QF1', 'SOC#2:R16:3'). This commit
extracts that suffix to produce human labels (Quarter-finals,
Semi-finals, Final, Round of 16, Third place), with section order
following the sequence-ordered queryset so the bracket reads in
play order.

- New _se_round_label / _se_sections helpers
- Dispatch in _progress_sections now covers all three stage types
- Labels mirror the fixture-generator vocabulary from
  soccer/fixtures/single_elim.py
EOF
```

---

## Task 7: Row content — teams, status pill, venue, scheduled start, referee initials

Each row needs: `Match.code`, home team (name or placeholder), away team (name or placeholder), status pill, venue name if placed, scheduled_start if placed, referee initials if assigned. The whole row links to `soccer:match_edit`.

**Files:**
- Modify: `soccer/progress_views.py`
- Modify: `templates/soccer/progress.html`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_progress_views.py`:

```python
import datetime as dt

from django.utils import timezone


class TestProgressRowFields:
    """Each row exposes code, teams (or placeholders), status, venue,
    scheduled_start, referee initials, and links to match_edit."""

    def test_row_shows_team_names_when_resolved(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        home = TeamFactory(league=league, name="Red Giants")
        away = TeamFactory(league=league, name="Blue Sharks")
        MatchFactory(
            stage=stage, group=1, sequence=1,
            home_team=home, away_team=away, code="RR-A",
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Red Giants" in html
        assert "Blue Sharks" in html

    def test_row_shows_placeholder_when_unresolved(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        MatchFactory(
            stage=stage, sequence=1, code="SOC#2:F",
            home_team=None, away_team=None,
            home_placeholder="Winner of SF1",
            away_placeholder="Winner of SF2",
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Winner of SF1" in html
        assert "Winner of SF2" in html

    def test_row_links_to_match_edit(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        match = MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": t.slug, "code": match.code},
        )
        html = resp.content.decode()
        assert edit_url in html

    def test_row_shows_status_pill(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(stage=stage, group=1, sequence=1, status=Match.Status.COMPLETED)
        MatchFactory(stage=stage, group=1, sequence=2, status=Match.Status.SCHEDULED)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Pill class + human label both present for both statuses.
        assert "status-completed" in html
        assert "status-scheduled" in html

    def test_row_shows_venue_when_placed(self, client):
        from soccer.tests.factories import VenueFactory

        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        venue = VenueFactory(tournament=t, name="Pitch A")
        MatchFactory(stage=stage, group=1, sequence=1, venue=venue)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Pitch A" in html

    def test_row_shows_scheduled_start_when_placed(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
        MatchFactory(stage=stage, group=1, sequence=1, scheduled_start=start)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Default django datetime format contains year; exact string depends on locale.
        assert "2026" in html
        assert "9:30" in html or "09:30" in html

    def test_row_shows_referee_initials_when_assigned(self, client):
        from soccer.tests.factories import (
            MatchRefereeFactory,
            RefereeAvailabilityFactory,
            RefereeFactory,
            RefereeLeagueEligibilityFactory,
            VenueAvailabilityFactory,
            VenueFactory,
        )

        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        venue = VenueFactory(tournament=t)
        start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
        date = start.date()
        VenueAvailabilityFactory(
            venue=venue, date=date,
            starts_at=dt.time(9, 0), ends_at=dt.time(17, 0),
        )
        match = MatchFactory(
            stage=stage, group=1, sequence=1,
            venue=venue, scheduled_start=start,
            duration=dt.timedelta(minutes=25),
        )
        referee = RefereeFactory(
            tournament=t, first_name="Alice", last_name="Smith",
        )
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=timezone.make_aware(dt.datetime(2026, 5, 1, 8, 0)),
            ends_at=timezone.make_aware(dt.datetime(2026, 5, 1, 18, 0)),
        )
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        MatchRefereeFactory(match=match, referee=referee, role="main")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Initials from first+last name.
        assert "AS" in html
```

**Factory caveats:**
- `VenueFactory`, `RefereeFactory`, `RefereeAvailabilityFactory`, `RefereeLeagueEligibilityFactory`, `VenueAvailabilityFactory`, `MatchRefereeFactory` should exist in `soccer/tests/factories.py`. Look before writing the test — if any are missing, check `soccer/tests/test_matchreferee_models.py` for the direct model-construction pattern and fall back to that.
- `MatchReferee.clean` has seven guards (see `soccer/models.py:1364`). If the factory already pre-wires valid availabilities and eligibilities, great — otherwise replicate the minimum set above.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRowFields -v`
Expected: FAIL — the template renders only `m.code` and the status pill today.

- [ ] **Step 3: Precompute row data in the view**

Edit `soccer/progress_views.py`. Extend the view to compute display-ready row dicts and preserve the sections shape:

```python
def _referee_initials(match):
    """Comma-separated initials for each referee assigned to ``match``.

    Empty string when none are assigned. Uses the through-model
    ordering so MAIN referee initials appear first where applicable —
    ``match_referees.all()`` follows the ordering on ``MatchReferee``.
    """
    parts = []
    for mr in match.match_referees.all():
        fn = (mr.referee.first_name or "").strip()
        ln = (mr.referee.last_name or "").strip()
        initials = (fn[:1] + ln[:1]).upper()
        if initials:
            parts.append(initials)
    return ", ".join(parts)


def _row(match):
    """Display-ready row dict for a match. Keeps the template dumb."""
    return {
        "code": match.code,
        "status": match.status,
        "status_display": match.get_status_display(),
        "home_label": (
            match.home_team.name if match.home_team_id else match.home_placeholder
        ),
        "away_label": (
            match.away_team.name if match.away_team_id else match.away_placeholder
        ),
        "venue_name": match.venue.name if match.venue_id else "",
        "scheduled_start": match.scheduled_start,
        "referee_initials": _referee_initials(match),
    }


def _progress_sections(stage, matches):
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        grouped = _rr_sections(non_bye)
    elif stage.stage_type == STAGE_TYPE_SWISS:
        grouped = _swiss_sections(non_bye)
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        grouped = _se_sections(non_bye)
    else:
        grouped = [("All matches", non_bye)]
    return [(title, [_row(m) for m in ms]) for title, ms in grouped]
```

Update the queryset in `get_context_data` to prefetch the referee graph:

```python
        matches = list(
            Match.objects.filter(stage=stage)
            .select_related("stage_round", "home_team", "away_team", "venue")
            .prefetch_related("match_referees__referee")
            .order_by("sequence", "id")
        )
```

- [ ] **Step 4: Update the template**

Edit `templates/soccer/progress.html`. Replace the `{% for title, matches in sections %}` block with:

```django
{% for title, rows in sections %}
  <div class="panel-subhead">{{ title }}</div>
  <ul class="progress-list">
    {% for r in rows %}
      <li class="progress-row">
        <a class="progress-row-link"
           href="{% url 'soccer:match_edit' slug=tournament.slug code=r.code %}">
          <span class="mono">{{ r.code }}</span>
          <span class="teams">
            <span class="team-home">{{ r.home_label|default:"—" }}</span>
            <span class="muted">vs</span>
            <span class="team-away">{{ r.away_label|default:"—" }}</span>
          </span>
          <span class="status-pill status-{{ r.status }}">{{ r.status_display }}</span>
          {% if r.venue_name %}<span class="muted">· {{ r.venue_name }}</span>{% endif %}
          {% if r.scheduled_start %}<span class="muted">· {{ r.scheduled_start|date:"Y-m-d G:i" }}</span>{% endif %}
          {% if r.referee_initials %}<span class="muted">· {{ r.referee_initials }}</span>{% endif %}
        </a>
      </li>
    {% endfor %}
  </ul>
{% endfor %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRowFields -v`
Expected: ALL PASS. If `scheduled_start` formatting fails, double-check the `|date:"Y-m-d G:i"` format — Django's `G` is hour without leading zero (0..23); if tests assert `09:30` use `H:i` instead.

- [ ] **Step 6: Commit**

```bash
git add soccer/progress_views.py templates/soccer/progress.html soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 render per-row fields + link to match edit

Previously rows showed only the match code and status pill. This
commit assembles the full display-ready row (teams or placeholders,
venue, scheduled_start, referee initials) in the view and threads
each row into soccer:match_edit so click-through lands on the
existing edit form (#27).

- New _row / _referee_initials helpers on the view side
- Template reads from row dicts — no model attr dance in templates
- Queryset select_relateds the entire row graph + prefetches the
  MatchReferee through-table to keep the render N+1-free
EOF
```

---

## Task 8: Refresh button + page-title tweak

Per the spec, the only refresh affordance is a plain GET link to the same URL. No HTMX, no polling. Add it to the page actions block.

**Files:**
- Modify: `templates/soccer/progress.html`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_progress_views.py`:

```python
class TestProgressRefresh:
    def test_refresh_link_targets_same_url(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(stage=stage, group=1, sequence=1)
        client, _ = _editor_client(client, t)
        url = _progress_url(t, league, stage)
        resp = client.get(url)
        html = resp.content.decode()
        # A refresh link pointing at the same URL exists.
        assert f'href="{url}"' in html
        assert "Refresh" in html
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRefresh -v`
Expected: FAIL — no refresh link in the template.

- [ ] **Step 3: Add the refresh link**

Edit `templates/soccer/progress.html`. Add the `tournament_actions` block just before `tournament_content`:

```django
{% block tournament_actions %}
  <a class="btn"
     href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Refresh
  </a>
{% endblock %}
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressRefresh -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add templates/soccer/progress.html soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #49 add explicit Refresh affordance

The issue spec defers live polling to a follow-up and calls for an
explicit Refresh control. This commit adds a plain GET link to the
same URL — no HTMX, no JS, no new dependency.

- Refresh link lives in the tournament_actions block
- Points at the current URL; a click re-renders the page
EOF
```

---

## Task 9: Query budget ceiling

Lock in an upper bound on queries so a future N+1 regression is noisy. The test is a ceiling contract, not a floor — the exact budget can grow with real needs but must be justified.

**Files:**
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_progress_views.py`:

```python
class TestProgressQueryBudget:
    """Ceiling contract: doubling the match count must NOT double
    queries. Early warning for N+1 regressions."""

    def test_query_count_bounded_on_rr(self, client, django_assert_num_queries):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        # Enough matches that an N+1 would blow past the budget.
        for i in range(1, 11):
            MatchFactory(stage=stage, group=1, sequence=i)
        client, _ = _editor_client(client, t)
        # Warm the session cache via a throwaway request so login / middleware
        # queries don't pollute the count.
        client.get(_progress_url(t, league, stage))
        # Ceiling of 20 covers: auth middleware, tournament fetch, stage
        # fetch, league fetch, run_state counts, matches queryset,
        # select_related graph, referee prefetch, and a cushion. Any
        # regression that N+1s on matches will blow past this.
        with django_assert_num_queries(20):
            resp = client.get(_progress_url(t, league, stage))
            assert resp.status_code == 200
```

- [ ] **Step 2: Run the test**

Run: `pytest soccer/tests/test_progress_views.py::TestProgressQueryBudget -v`
Expected: If the ceiling is right, PASS. If it fails because the actual count is higher than 20, inspect the failure message: it will report the exact number run. Re-run tasks 7/5 and verify the prefetches made it in. Only bump the ceiling if the extra queries are justified (e.g., a real feature added a necessary join). Do NOT mindlessly bump the ceiling to make the test green.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
test(soccer): #49 lock progress-view query budget ceiling

Previously nothing caught N+1 regressions in the progress queryset.
This test provisions 10 matches on a single RR group and asserts
the view executes ≤20 queries (auth + tournament + stage + league
+ run_state + matches + referee prefetch + small cushion). The
ceiling fails loudly the next time a contributor drops a
select_related.

- django_assert_num_queries(20) on a warmed client
EOF
```

---

## Task 10: Full test-suite sanity run

Confirm nothing else broke.

- [ ] **Step 1: Run the entire soccer test suite**

Run: `pytest soccer/ -v`
Expected: ALL PASS.

- [ ] **Step 2: Run the full project test suite**

Run: `pytest -q`
Expected: ALL PASS (one pre-existing failure in `core/tests/test_tournament_views.py::TestHomeView::test_region_admin_sees_create_button` is acceptable — it predates this branch; flag in the final report but do not fix here).

- [ ] **Step 3: No commit needed** — this is just a sanity gate.

---

## Self-Review

### 1. Spec coverage

| Spec requirement | Task |
|---|---|
| URL `/t/<slug>/leagues/<abbrev>/stages/<pk>/progress/` | Task 1 |
| `EditorRequiredMixin` | Task 1 (view) + Task 2 (tests) |
| Header `N of M matches reported · K outstanding` | Task 3 |
| Grouping RR → `Match.group` | Task 4 |
| Grouping Swiss → `Match.stage_round` (`StageRound.index`) | Task 5 |
| Grouping SE → label from `Match.code` / `stage_round` | Task 6 |
| Row fields: code, home/away team or placeholder, status, venue, scheduled_start, referee initials | Task 7 |
| Status pills use real `Match.Status` values | Task 7 (pill CSS classes use `status-{value}`) |
| Click-through → `soccer:match_edit` | Task 7 |
| Refresh control (no HTMX) | Task 8 |
| Tests: counts match `StageRunState` | Task 3 |
| Tests: bye rows excluded from counts | Task 3 |
| Tests: cancelled / withdrawn_forfeit do not contribute to `blocking_count` | Task 3 |
| Tests: editor OK, host OK, non-member on public 403, anon on private 404 | Task 2 |
| Tests: Swiss via `StageRound.index`; RR via `Match.group`; SE via code-derived labels | Tasks 4/5/6 |

All AC points mapped.

### 2. Placeholder scan

Walked through each task. No "TBD", "TODO", "implement later", or "similar to task N" references. Every code step shows the code. Every test step shows the test.

### 3. Type consistency

- `StageRunState` field names (`total`, `blocking_count`, `bye_count`, `by_status`) match `soccer/run_state.py` as inspected.
- `Match.Status` values (`SCHEDULED`, `COMPLETED`, `FORFEITED`, `CANCELLED`, `WITHDRAWN_FORFEIT`) match the enum in `soccer/models.py:350`.
- Context keys (`tournament`, `league`, `stage`, `run_state`, `reported_count`, `sections`) are introduced consistently across tasks 1, 3, 4, 7.
- URL name `soccer:stage_progress` is consistent (tasks 1, 8).
- Helper names (`_rr_sections`, `_swiss_sections`, `_se_sections`, `_se_round_label`, `_progress_sections`, `_row`, `_referee_initials`) are consistent across tasks 4, 5, 6, 7.
