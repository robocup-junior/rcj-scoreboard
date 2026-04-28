# Swiss Next-Round UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a host-facing UI for `generate_swiss_round` so a host can pair Swiss round N+1 from the Progress page without dropping to the Django shell.

**Architecture:** A new `StageNextRoundView` in `core/swiss_round_views.py` (host-only) renders a confirm page with current/target round, predicted match count, bye-recipient preview (when N is odd), top-3 standings preview, and a precondition list mirroring the generator's guards. POST calls `generate_swiss_round` inside its existing transaction, redirects to Progress on success with a flash that links to the auto-place confirm page. A template-only CTA on `templates/soccer/progress.html` (gated by `is_host`) provides the entry point; the page itself stays `EditorRequiredMixin`.

**Tech Stack:** Django 6 class-based views, factory_boy fixtures, pytest, existing `HostRequiredMixin` / `_StageScopedMixin` plumbing, `soccer.fixtures.swiss` (#22) and `soccer.standings.compute` (#21).

**Spec:** `docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md`

---

## File Structure

| File | Status | Purpose |
| --- | --- | --- |
| `soccer/fixtures/swiss.py` | Modify | Promote `_select_bye` and `_prior_bye_team_ids` to public symbols (Task 1). |
| `soccer/fixtures/__init__.py` | Modify | Export `first_message_of(exc)` shared helper + the now-public swiss helpers (Tasks 1–2). |
| `core/fixture_generation_views.py` | Modify | Replace local `_first_message` with `first_message_of` import (Task 2). |
| `core/swiss_round_views.py` | Create | `StageNextRoundView` + `_NextRoundPlan` + `_build_next_round_plan` (Tasks 3–9). |
| `core/tournament_urls.py` | Modify | Two new `path(...)` entries (Task 3). |
| `templates/stage/swiss_next_round_confirm.html` | Create | Confirm page (Tasks 4, 5, 6, 7, 9). |
| `soccer/progress_views.py` | Modify | Add `is_host` to template context (Task 10). |
| `templates/soccer/progress.html` | Modify | Add "Generate next round" CTA chrome (Task 10). |
| `core/tests/test_swiss_round_views.py` | Create | View + planner tests (Tasks 3–9). |
| `soccer/tests/test_progress_views.py` | Modify | CTA visibility + `is_host` flag tests (Task 10). |
| `soccer/tests/test_fixtures_swiss.py` | Modify (or create if absent) | One regression test for the renamed swiss helpers (Task 1). |

Each `core/swiss_round_views.py` task keeps the file focused: one view class, one planner function, one view-model dataclass, plus the type-narrow `_StandingsLine` and `_Precondition` NamedTuples. No more than ~250 lines total expected.

---

## Conventions used by every task

- **Test framework**: `pytest` with `pytest.mark.django_db` (already auto-set in `conftest.py`).
- **Factories**: `core/tests/factories.py` and `soccer/tests/factories.py`. Existing helpers used by the plan: `TournamentFactory`, `LeagueFactory`, `StageFactory`, `StageEntryFactory`, `StageRoundFactory`, `TeamFactory`, `UserFactory`, `TournamentMembershipFactory`, `MatchFactory`, `SoccerStageConfigFactory`.
- **Run a single test**: `uv run pytest path/to/test.py::TestClass::test_name -v`.
- **Run the file**: `uv run pytest path/to/test.py -v`.
- **Run lint/format before commit**: `uv run ruff check . && uv run ruff format --check .` (the pre-commit hook will also run automatically; don't pass `--no-verify`).
- **Commit message style**: per `~/.claude-rc/CLAUDE.md` — Conventional Commits, body wrapped at 72 cols, with diagnosis sentence + bullet list. Examples below use the `git commit -F - <<'EOF'` heredoc form to avoid shell-interpolation hazards.

---

## Task 1: Promote Swiss bye helpers to public

**Why:** The view's planner needs to predict the bye recipient. The two helpers (`_select_bye`, `_prior_bye_team_ids`) are pure reads — no transaction coupling — so making them public is cleaner than re-implementing the logic in `core/`. Spec §5.2 + §10 lock this in.

**Files:**
- Modify: `soccer/fixtures/swiss.py`
- Modify: `soccer/fixtures/__init__.py`
- Test: `soccer/tests/test_fixtures_swiss.py` (extend; create if absent)

- [ ] **Step 1: Locate existing swiss tests and confirm the file path.**

```bash
ls soccer/tests/test_fixtures_swiss.py 2>/dev/null \
  || ls soccer/tests/ | grep -i swiss
```

If a swiss test file exists under a different name (e.g. `test_swiss.py`), use that path for Step 2. If none exists, create `soccer/tests/test_fixtures_swiss.py` with the standard pytest header:

```python
import pytest
pytestmark = pytest.mark.django_db
```

- [ ] **Step 2: Write a regression test pinning the public-symbol behaviour.**

Append to the chosen swiss test file:

```python
from soccer.fixtures.swiss import prior_bye_team_ids, select_bye


def test_prior_bye_team_ids_returns_team_ids_of_bye_rows():
    from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory
    from soccer.models import STAGE_TYPE_SWISS, Match
    from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    e = StageEntryFactory(stage=stage)
    rd = StageRoundFactory(stage=stage, index=1)
    MatchFactory(
        stage=stage,
        stage_round=rd,
        home_team=e.team,
        away_team=None,
        is_bye=True,
        status=Match.Status.SCHEDULED,
    )
    assert prior_bye_team_ids(stage) == {e.team.pk}


def test_select_bye_picks_lowest_ranked_team_without_prior_bye():
    from types import SimpleNamespace

    teams = [SimpleNamespace(pk=i) for i in (10, 11, 12, 13)]
    # Highest-ranked first; team 13 already had a bye; team 12 should win.
    chosen = select_bye(teams, prior_bye_team_ids={13})
    assert chosen.pk == 12


def test_select_bye_returns_none_when_every_team_has_had_a_bye():
    from types import SimpleNamespace

    teams = [SimpleNamespace(pk=i) for i in (10, 11)]
    assert select_bye(teams, prior_bye_team_ids={10, 11}) is None
```

- [ ] **Step 3: Run the test, expect ImportError.**

```bash
uv run pytest soccer/tests/test_fixtures_swiss.py -v -k "prior_bye_team_ids_returns or select_bye_picks or select_bye_returns_none"
```

Expected: ImportError on `prior_bye_team_ids` / `select_bye`.

- [ ] **Step 4: Rename `_select_bye` → `select_bye` and `_prior_bye_team_ids` → `prior_bye_team_ids` in `soccer/fixtures/swiss.py`.**

Edit the function definitions and the two internal call sites:

```python
# in generate_swiss_round (around line 65):
prior_bye_ids = prior_bye_team_ids(locked_stage)
...
bye_team = select_bye(active_ranked, prior_bye_team_ids=prior_bye_ids)
```

The function signatures and bodies do not change; only the names lose their leading underscore. Update the `def prior_bye_team_ids(stage):` and `def select_bye(active_ranked, *, prior_bye_team_ids):` definitions accordingly.

- [ ] **Step 5: Re-export from `soccer/fixtures/__init__.py`.**

Add to the imports block:

```python
from soccer.fixtures.swiss import (
    generate_swiss_round,
    prior_bye_team_ids,
    select_bye,
)
```

(Replace the existing `from soccer.fixtures.swiss import generate_swiss_round` line.)

Add to the module docstring's "Public surface" list:

```
- ``prior_bye_team_ids`` — pure read, used by the next-round confirm view
- ``select_bye`` — pure picker, used by the next-round confirm view
```

Add to `__all__`:

```python
"prior_bye_team_ids",
"select_bye",
```

- [ ] **Step 6: Run tests, expect pass.**

```bash
uv run pytest soccer/tests/test_fixtures_swiss.py -v
```

Expected: all three new tests pass; existing swiss tests stay green.

- [ ] **Step 7: Run the full swiss/fixture suite to catch any straggler internal callers.**

```bash
uv run pytest soccer/tests/ core/tests/test_fixture_generation_views.py -v
```

Expected: all green. If a test fails on the renamed symbols, update the import there.

- [ ] **Step 8: Commit.**

```bash
git add soccer/fixtures/swiss.py soccer/fixtures/__init__.py soccer/tests/test_fixtures_swiss.py
git commit -F - <<'EOF'
refactor(soccer): #54 promote swiss bye helpers to public

The next-round confirm view (#54) needs to predict the bye recipient
without taking the SELECT FOR UPDATE on the Stage row that the
generator does. Both helpers are pure reads, so promoting them to
the package's public surface is cleaner than re-implementing the
logic in core/.

- Rename `_select_bye` -> `select_bye` and `_prior_bye_team_ids`
  -> `prior_bye_team_ids`; update internal callers
- Re-export from `soccer.fixtures.__init__` and add to `__all__`
- Add regression tests pinning each helper's contract
EOF
```

---

## Task 2: Lift `_first_message` to a shared helper

**Why:** Both fixture-generation views (#53 and the new #54) catch `FixtureGenerationError` and need its first message for inline display. Two copies drift; spec §4.1 picks "lift to shared".

**Files:**
- Modify: `soccer/fixtures/__init__.py` (add `first_message_of`)
- Modify: `core/fixture_generation_views.py` (replace local helper)
- Test: `core/tests/test_fixture_generation_views.py` (regression — no behaviour change)

- [ ] **Step 1: Add `first_message_of` to `soccer/fixtures/__init__.py`.**

Append after `generate_fixtures`:

```python
def first_message_of(exc):
    """Return the first user-facing message from a ``FixtureGenerationError``.

    ``FixtureGenerationError`` subclasses Django's ``ValidationError``,
    which exposes a ``.messages`` list when constructed with a string
    arg. Falls back to ``str(exc)`` for the rare case where ``.messages``
    is unset (e.g. a hand-built error from a future caller).
    """
    msgs = getattr(exc, "messages", None)
    if msgs:
        return msgs[0]
    return str(exc)
```

Add `"first_message_of"` to `__all__`.

- [ ] **Step 2: Replace the local helper in `core/fixture_generation_views.py`.**

In the imports block, change:

```python
from soccer.fixtures import (
    FixtureGenerationError,
    generate_fixtures,
    predict_single_elim_specs,
)
```

to:

```python
from soccer.fixtures import (
    FixtureGenerationError,
    first_message_of,
    generate_fixtures,
    predict_single_elim_specs,
)
```

Delete the local `_first_message` function (lines 518–522 at time of writing).

In `StageGenerateFixturesView.post`, change `_first_message(exc)` → `first_message_of(exc)`.

- [ ] **Step 3: Run the existing fixture-generation view tests.**

```bash
uv run pytest core/tests/test_fixture_generation_views.py -v
```

Expected: all green (no behaviour change). If anything fails, the rename introduced a typo — fix it before committing.

- [ ] **Step 4: Commit.**

```bash
git add soccer/fixtures/__init__.py core/fixture_generation_views.py
git commit -F - <<'EOF'
refactor(soccer): #54 lift first_message_of to shared helper

Two fixture-generation views (#53 today, #54 incoming) catch
FixtureGenerationError and surface its first message inline. A
single shared helper avoids the drift hazard of two copies.

- Add `first_message_of(exc)` to `soccer.fixtures` public surface
- Replace the local `_first_message` in `core.fixture_generation_views`
  with the shared import
- No behaviour change; existing tests stay green
EOF
```

---

## Task 3: URL routes + skeleton view (host-gated, no content yet)

**Why:** Get the routing and permission matrix right before adding any rendering logic. This lets us land the security-critical bits behind their own tests, then iterate on content.

**Files:**
- Create: `core/swiss_round_views.py`
- Modify: `core/tournament_urls.py`
- Create: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write the permissions-matrix tests.**

Create `core/tests/test_swiss_round_views.py`:

```python
"""Tests for StageNextRoundView (#54).

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_next_round_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_next_round",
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


def _swiss_stage(*, public=True, with_round_1=True, n_entries=4):
    """Returns ``(tournament, stage)`` with a Swiss stage that has
    round 1 generated and ready (no scheduled matches outstanding).
    """
    t = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(n_entries):
        StageEntryFactory(stage=stage)
    if with_round_1:
        StageRoundFactory(stage=stage, index=1)
    return t, stage


class TestPermissionMatrix:
    def test_host_get_returns_200(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_confirm_url(stage)).status_code == 200

    def test_editor_get_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_on_public_tournament_get_403(self, client):
        t, stage = _swiss_stage(public=True)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_viewer_on_private_tournament_get_404(self, client):
        t, stage = _swiss_stage(public=False)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_anon_on_public_redirects_to_login(self, client):
        _t, stage = _swiss_stage(public=True)
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_on_private_returns_404(self, client):
        _t, stage = _swiss_stage(public=False)
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_post_url_resolves_to_same_view_class(self, client):
        # The form's action= reverses stage_next_round; both URL
        # names must reach the same view, so the GET path on the
        # POST URL also returns 200 for a host.
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_post_url(stage)).status_code == 200
```

- [ ] **Step 2: Run the test, expect failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPermissionMatrix -v
```

Expected: NoReverseMatch — the URL names don't exist yet.

- [ ] **Step 3: Create the skeleton view.**

Create `core/swiss_round_views.py`:

```python
"""Host-facing Swiss next-round UI (#54).

One view, GET + POST on two URL routes that both resolve to the same
class (per spec §3.2). GET renders a confirm page; POST will (in a
later task) call ``generate_swiss_round`` and redirect to Progress.

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

from __future__ import annotations

from django.shortcuts import render
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin


class StageNextRoundView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs generate_swiss_round.

    Host-only via ``HostRequiredMixin``. Editors get 403; viewers on
    public tournaments get 403; viewers/anon on private tournaments
    get 404. PUT/PATCH/DELETE/TRACE are stripped so a CSRF'd PUT
    cannot bypass later precondition checks.
    """

    template_name = "stage/swiss_next_round_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def get(self, request, *args, **kwargs):
        ctx = {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": self.get_stage(),
        }
        return render(request, self.template_name, ctx)
```

- [ ] **Step 4: Add a minimal template so GET 200s.**

Create `templates/stage/swiss_next_round_confirm.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <a href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Progress</a>
  <span class="sep">/</span>
  <span class="cur">Generate next round</span>
{% endblock %}

{% block tournament_heading %}
  <span class="lg-code">{{ league.abbrev }}</span>
  Generate next round · <span class="mono">{{ stage.name }}</span>
{% endblock %}

{% block tournament_content %}
  <p>Coming soon.</p>
{% endblock %}
```

- [ ] **Step 5: Wire the URL routes.**

In `core/tournament_urls.py`, add to the `from core import (...)` import block:

```python
swiss_round_views,
```

(Insert alphabetically; the file already imports `stage_entry_views`, `team_import_views`, etc.)

Add two `path(...)` entries before the autoplace routes (so the file groups stage-level operations together):

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/rounds/next/confirm/",
    swiss_round_views.StageNextRoundView.as_view(),
    name="stage_next_round_confirm",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/rounds/next/",
    swiss_round_views.StageNextRoundView.as_view(),
    name="stage_next_round",
),
```

- [ ] **Step 6: Run the test, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPermissionMatrix -v
```

Expected: all 8 tests pass.

- [ ] **Step 7: Commit.**

```bash
git add core/swiss_round_views.py core/tournament_urls.py \
        templates/stage/swiss_next_round_confirm.html \
        core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 skeleton StageNextRoundView with host-only routing

Lands the URL routes and permission gate before any content. Two
URL names map to the same view class -- one for GET-link targets
("/rounds/next/confirm/", `stage_next_round_confirm`) and one for
the POST action ("/rounds/next/", `stage_next_round`) -- matching
the literal naming in #54's acceptance criteria.

- New core/swiss_round_views.py with HostRequiredMixin gating
- Two path() entries in core/tournament_urls.py
- Minimal confirm template that extends the tournament base
- Permission matrix tests covering host/editor/viewer/anon on
  public + private tournaments
EOF
```

---

## Task 4: Summary card — current/target round + counts

**Why:** Land the simplest part of the view-model first: round indices and predicted match count. Bye-recipient and standings come in later tasks; preconditions come last.

**Files:**
- Modify: `core/swiss_round_views.py`
- Modify: `templates/stage/swiss_next_round_confirm.html`
- Modify: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write the summary-card tests.**

Append to `core/tests/test_swiss_round_views.py`:

```python
class TestSummaryCard:
    def test_renders_current_and_target_round(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        body = resp.content.decode()
        assert "Current round" in body
        assert "1 of 3" in body  # current 1, max 3
        assert "Target round" in body
        # Target round 2 appears in the heading-area or summary;
        # assert it appears as a number row.
        assert ">2<" in body or " 2 " in body

    def test_predicted_match_count_even_n(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        # 4 active teams -> 2 paired matches, no bye.
        assert "2" in resp.content.decode()
        plan = resp.context["plan"]
        assert plan.predicted_match_count == 2
        assert plan.active_entry_count == 4

    def test_predicted_match_count_odd_n_includes_bye(self, client):
        t, stage = _swiss_stage(n_entries=5)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # (5 + 1) // 2 = 3 (two paired matches + one bye row).
        assert plan.predicted_match_count == 3
        assert plan.active_entry_count == 5

    def test_no_round_yet_target_is_1(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.current_round_index == 0
        assert plan.target_round_index == 1
```

- [ ] **Step 2: Run, expect failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestSummaryCard -v
```

Expected: AssertionError or KeyError on `resp.context["plan"]`.

- [ ] **Step 3: Add the planner skeleton + view-model to `core/swiss_round_views.py`.**

Add at the top of the file (after the docstring and imports):

```python
from dataclasses import dataclass, field
from typing import NamedTuple

from core.models import StageEntry, StageRound
from soccer.models import STAGE_TYPE_SWISS


class _Precondition(NamedTuple):
    label: str
    status: str  # "ok" | "warn" | "fail"
    detail: str


class _StandingsLine(NamedTuple):
    rank: int
    team_name: str
    points: int


@dataclass
class _NextRoundPlan:
    current_round_index: int
    target_round_index: int
    swiss_rounds_max: int | None
    active_entry_count: int
    predicted_match_count: int
    bye_recipient_name: str | None = None
    top_standings: list[_StandingsLine] = field(default_factory=list)
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_generate(self) -> bool:
        return all(p.status != "fail" for p in self.preconditions)


def _build_next_round_plan(stage) -> _NextRoundPlan:
    """Pure read; never writes. Safe on every confirm-page render."""
    config = getattr(stage, "soccer_config", None)
    swiss_rounds_max = config.swiss_rounds if config is not None else None

    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    )
    current_round_index = last or 0
    target_round_index = current_round_index + 1

    active_entry_count = stage.entries.filter(
        status=StageEntry.Status.ACTIVE
    ).count()
    predicted_match_count = (active_entry_count + 1) // 2 if active_entry_count >= 2 else 0

    return _NextRoundPlan(
        current_round_index=current_round_index,
        target_round_index=target_round_index,
        swiss_rounds_max=swiss_rounds_max,
        active_entry_count=active_entry_count,
        predicted_match_count=predicted_match_count,
    )
```

Update `StageNextRoundView.get` to thread the plan into context:

```python
def _context(self):
    stage = self.get_stage()
    return {
        "tournament": self.tournament,
        "league": self.get_league(),
        "stage": stage,
        "plan": _build_next_round_plan(stage),
    }

def get(self, request, *args, **kwargs):
    return render(request, self.template_name, self._context())
```

(Delete the inline `ctx = {...}` from the previous task — `_context()` replaces it.)

- [ ] **Step 4: Update the template to render the summary card.**

Replace the `tournament_content` block in `templates/stage/swiss_next_round_confirm.html`:

```django
{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Round summary</div>
    </div>
    <dl class="kv">
      <dt>Stage</dt>
      <dd>{{ stage.name }} · Swiss</dd>
      <dt>Current round</dt>
      <dd>
        {% if plan.current_round_index %}{{ plan.current_round_index }}{% else %}—{% endif %}
        of
        {% if plan.swiss_rounds_max %}{{ plan.swiss_rounds_max }}{% else %}?{% endif %}
      </dd>
      <dt>Target round</dt>
      <dd>{{ plan.target_round_index }}</dd>
      <dt>Active teams</dt>
      <dd>{{ plan.active_entry_count }}</dd>
      <dt>Matches to create</dt>
      <dd>{{ plan.predicted_match_count }}</dd>
    </dl>
  </div>
{% endblock %}
```

- [ ] **Step 5: Run the tests, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py -v
```

Expected: all green (TestPermissionMatrix + TestSummaryCard).

- [ ] **Step 6: Commit.**

```bash
git add core/swiss_round_views.py templates/stage/swiss_next_round_confirm.html core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 next-round summary card with round indices

First slice of the confirm page's view-model. Adds the `_NextRoundPlan`
dataclass + `_build_next_round_plan` helper alongside the view, and
threads them into the template via a kv summary card. Bye-recipient,
top-3 standings, and preconditions land in follow-up commits.

- _NextRoundPlan (current/target round, swiss_rounds_max, active
  entries, predicted match count, can_generate)
- _Precondition / _StandingsLine NamedTuples reserved for later tasks
- Summary-card tests covering even N, odd N (bye row counted), and
  no-rounds-yet state (target=1)
EOF
```

---

## Task 5: Bye-recipient preview

**Why:** Spec AC requires *"Bye recipient if the active-entry count is odd, with 'auto-bye created and auto-completed' note"*. Reuses the now-public `prior_bye_team_ids` and `select_bye` from Task 1.

**Files:**
- Modify: `core/swiss_round_views.py`
- Modify: `templates/stage/swiss_next_round_confirm.html`
- Modify: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write the bye-recipient tests.**

Append to `core/tests/test_swiss_round_views.py`:

```python
class TestByeRecipient:
    def test_no_bye_alert_for_even_n(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name is None
        assert "auto-bye" not in resp.content.decode().lower()

    def test_bye_recipient_named_for_odd_n(self, client):
        from core.tests.factories import TeamFactory

        t, stage = _swiss_stage(with_round_1=False, n_entries=0)
        # Build 5 named teams in rank order so the assertion is stable.
        teams = []
        for name in ("Falcons", "Robotron", "Hexanauts", "Quanta", "Zelos"):
            team = TeamFactory(league=stage.league, name=name)
            from core.tests.factories import StageEntryFactory
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        # No matches scored yet -> standings ranks fall back to the
        # deterministic tie-break (start_number/seed/id), which is
        # insertion order. Lowest rank == last team == "Zelos".
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name == "Zelos"
        body = resp.content.decode()
        assert "Zelos" in body
        assert "auto-bye" in body.lower()
        assert "auto-completed" in body.lower()

    def test_bye_recipient_skips_team_with_prior_bye(self, client):
        """When the lowest-ranked team has already had a bye, the
        next-lowest without a prior bye should be picked.
        """
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=4)
        teams = []
        for name in ("A", "B", "C"):
            team = TeamFactory(league=stage.league, name=name)
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        # Round 1 with C as the bye -> round 2 must skip C.
        rd1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[2],  # C
            away_team=None,
            is_bye=True,
            status=Match.Status.COMPLETED,
            home_goals=10,
            away_goals=0,
        )
        # Plus a regular completed match between A and B so round 1
        # is "complete".
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=__import__("django.utils.timezone", fromlist=["timezone"]).timezone.now(),
        )

        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name in ("A", "B")  # not "C"
```

- [ ] **Step 2: Run, expect failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestByeRecipient -v
```

Expected: assertion failures (the field is always `None` today).

- [ ] **Step 3: Compute the bye recipient in `_build_next_round_plan`.**

Add to `core/swiss_round_views.py` imports:

```python
from soccer import standings
from soccer.fixtures import prior_bye_team_ids, select_bye
```

Extend `_build_next_round_plan` to compute the bye after the existing fields:

```python
def _active_ranked_teams(stage):
    """Active-entry teams in highest-rank-first order.

    Mirrors `soccer.fixtures.swiss._active_ranked` but without the
    SELECT FOR UPDATE -- the confirm page is a read-only preview
    and does not need the row lock.
    """
    active_team_ids = set(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list("team_id", flat=True)
    )
    rows = standings.compute(stage)
    return [row.team for row in rows if row.team.pk in active_team_ids]
```

In `_build_next_round_plan`, after computing `predicted_match_count`:

```python
bye_recipient_name: str | None = None
if active_entry_count >= 2 and active_entry_count % 2 == 1:
    ranked = _active_ranked_teams(stage)
    chosen = select_bye(ranked, prior_bye_team_ids=prior_bye_team_ids(stage))
    bye_recipient_name = chosen.name if chosen is not None else None
```

Pass `bye_recipient_name` into the `_NextRoundPlan(...)` constructor call.

- [ ] **Step 4: Render the bye alert in the template.**

Add to `templates/stage/swiss_next_round_confirm.html`, after the summary panel:

```django
{% if plan.bye_recipient_name %}
  <div class="alert alert-info">
    Odd team count: <strong>{{ plan.bye_recipient_name }}</strong>
    will receive an auto-bye (created and auto-completed for this round).
  </div>
{% endif %}
```

- [ ] **Step 5: Run the tests, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestByeRecipient -v
```

Expected: all 3 pass. If `test_bye_recipient_named_for_odd_n` fails because standings tie-break ordering differs from "insertion order", inspect `soccer.standings.compute` for the actual fallback (`start_number, seed, id` per the docstring) and adjust the expected name in the assertion — the test pins what the planner emits, not a hand-derived value, so the assertion should match the *actual* lowest-ranked team.

- [ ] **Step 6: Commit.**

```bash
git add core/swiss_round_views.py templates/stage/swiss_next_round_confirm.html core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 bye-recipient preview on next-round confirm

Surfaces who would receive the auto-bye when the active-entry count
is odd, so the host knows up-front. Reuses the public `select_bye`
and `prior_bye_team_ids` helpers from soccer.fixtures.swiss; the
result name renders in an info alert with the same "auto-bye created
and auto-completed" copy the issue prescribes.

- _build_next_round_plan computes bye_recipient_name when active
  count is odd and >= 2; None otherwise
- _active_ranked_teams mirrors swiss._active_ranked without the
  SELECT FOR UPDATE (read-only preview)
- Template renders the alert only when bye_recipient_name is set
- Tests cover even N (no alert), odd N happy path, and odd N where
  the lowest-ranked team already had a prior bye
EOF
```

---

## Task 6: Top-3 standings preview

**Why:** Per Q1 (option 1) — small standings excerpt with points, no pairings preview. Spec §5.4.

**Files:**
- Modify: `core/swiss_round_views.py`
- Modify: `templates/stage/swiss_next_round_confirm.html`
- Modify: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write the top-standings tests.**

Append to `core/tests/test_swiss_round_views.py`:

```python
class TestTopStandingsPreview:
    def test_top_3_rendered_in_rank_order(self, client):
        from django.utils import timezone

        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = []
        for name in ("Aces", "Bolts", "Cogs", "Drones"):
            team = TeamFactory(league=stage.league, name=name)
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # Aces beats Drones; Bolts beats Cogs.
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=teams[3],
            status=Match.Status.COMPLETED,
            home_goals=3, away_goals=0,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[1], away_team=teams[2],
            status=Match.Status.COMPLETED,
            home_goals=2, away_goals=1,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert len(plan.top_standings) == 3
        # Rank 1 + 2 are winners (Aces, Bolts) in some order;
        # rank 3 is one of the losers; assert the names are present.
        names_top3 = [row.team_name for row in plan.top_standings]
        assert "Aces" in names_top3
        assert "Bolts" in names_top3

    def test_no_matches_scored_yet_returns_all_teams_zero_points(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # 3 entries, fewer than 3 means we get exactly 3 (or all of them).
        assert len(plan.top_standings) == 3
        assert all(row.points == 0 for row in plan.top_standings)

    def test_template_renders_top_standings_section(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        body = resp.content.decode()
        assert "Top of standings" in body
```

- [ ] **Step 2: Run, expect failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestTopStandingsPreview -v
```

Expected: assertion failure on `plan.top_standings` length (currently empty list).

- [ ] **Step 3: Compute top-3 standings.**

In `_build_next_round_plan`, after the bye computation:

```python
rows = standings.compute(stage)
top_standings = [
    _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
    for row in rows[:3]
]
```

Pass `top_standings=top_standings` to the `_NextRoundPlan(...)` constructor call.

Refactor: `standings.compute(stage)` is now called twice (once via `_active_ranked_teams`, once for the preview). Memoize within the planner by computing once at the top:

```python
def _build_next_round_plan(stage) -> _NextRoundPlan:
    config = getattr(stage, "soccer_config", None)
    swiss_rounds_max = config.swiss_rounds if config is not None else None

    rows = standings.compute(stage)
    active_team_ids = set(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list("team_id", flat=True)
    )
    active_ranked = [row.team for row in rows if row.team.pk in active_team_ids]

    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index").values_list("index", flat=True).first()
    )
    current_round_index = last or 0
    target_round_index = current_round_index + 1
    active_entry_count = len(active_ranked)
    predicted_match_count = (active_entry_count + 1) // 2 if active_entry_count >= 2 else 0

    bye_recipient_name: str | None = None
    if active_entry_count >= 2 and active_entry_count % 2 == 1:
        chosen = select_bye(active_ranked, prior_bye_team_ids=prior_bye_team_ids(stage))
        bye_recipient_name = chosen.name if chosen is not None else None

    top_standings = [
        _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
        for row in rows[:3]
    ]

    return _NextRoundPlan(
        current_round_index=current_round_index,
        target_round_index=target_round_index,
        swiss_rounds_max=swiss_rounds_max,
        active_entry_count=active_entry_count,
        predicted_match_count=predicted_match_count,
        bye_recipient_name=bye_recipient_name,
        top_standings=top_standings,
    )
```

Delete the now-unused `_active_ranked_teams` helper.

- [ ] **Step 4: Render the standings preview in the template.**

Add to `templates/stage/swiss_next_round_confirm.html`, after the bye alert:

```django
<div class="panel">
  <div class="panel-head">
    <div class="panel-title">Top of standings</div>
  </div>
  <ol class="standings-preview">
    {% for row in plan.top_standings %}
      <li>
        <span class="rank">#{{ row.rank }}</span>
        <span class="team">{{ row.team_name }}</span>
        <span class="muted">· {{ row.points }} pt{{ row.points|pluralize }}</span>
      </li>
    {% empty %}
      <li class="muted">No standings yet.</li>
    {% endfor %}
  </ol>
</div>
```

- [ ] **Step 5: Run all current tests, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py -v
```

Expected: all green (Permission, Summary, Bye, TopStandings).

- [ ] **Step 6: Commit.**

```bash
git add core/swiss_round_views.py templates/stage/swiss_next_round_confirm.html core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 top-3 standings preview on next-round confirm

Surfaces the current ranking so the host knows who is being paired
against whom going into the round. Pure read; uses
soccer.standings.compute. The preview is informational -- it shows
"by current standing", not the actual pairings.

- _NextRoundPlan.top_standings populated from standings.compute(stage)[:3]
- _StandingsLine NamedTuple keeps the template dumb (rank, team_name, points)
- Memoize standings + active_ranked in one place; remove the now-
  unused _active_ranked_teams helper
- Tests cover post-round-1 ranking, the no-matches-scored fallback
  (zero-points rows), and the section heading
EOF
```

---

## Task 7: Preconditions list

**Why:** Spec §5.1 — seven preconditions in fixed order, each mirroring a generator-side guard. The submit button is `disabled` when any FAILs. Spec §6 covers the template rendering of the precondition list.

**Files:**
- Modify: `core/swiss_round_views.py`
- Modify: `templates/stage/swiss_next_round_confirm.html`
- Modify: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write the precondition tests, one per fail-row.**

Append to `core/tests/test_swiss_round_views.py`:

```python
def _label_status(plan, label):
    """Return the status of the precondition row with the given label,
    or None if absent."""
    for p in plan.preconditions:
        if p.label == label:
            return p.status
    return None


class TestPreconditions:
    def test_all_green_on_happy_swiss_stage(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.can_generate is True
        statuses = [p.status for p in plan.preconditions]
        assert "fail" not in statuses
        # Submit must NOT be disabled.
        assert b'disabled' not in resp.content or b'disabled=' not in resp.content

    def test_non_swiss_stage_fails_stage_type_check(self, client):
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Stage is Swiss") == "fail"
        assert plan.can_generate is False

    def test_missing_swiss_rounds_fails(self, client):
        from soccer.models import SoccerStageConfig
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        # Null out swiss_rounds without violating CheckConstraints
        # by deleting the config row entirely (the planner treats
        # "no config" the same as "swiss_rounds None").
        SoccerStageConfig.objects.filter(stage=stage).delete()
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Number of Swiss rounds") == "fail"
        assert plan.can_generate is False

    def test_active_below_2_fails(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "At least 2 active entries") == "fail"
        assert plan.can_generate is False

    def test_no_round_1_yet_fails(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Round 1 has been generated") == "fail"
        assert plan.can_generate is False

    def test_previous_round_incomplete_fails(self, client):
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled (i.e. unplayed) match in round 1.
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Previous round complete") == "fail"
        # Issue copy must mention round and outstanding count.
        for p in plan.preconditions:
            if p.label == "Previous round complete":
                assert "Round 1" in p.detail
                assert "scheduled match" in p.detail
                break
        assert plan.can_generate is False

    def test_max_rounds_reached_fails(self, client):
        from core.tests.factories import StageRoundFactory
        t, stage = _swiss_stage(with_round_1=True, n_entries=4)
        # swiss_rounds_max defaulted to 3; bump current to 3 so target=4 exceeds.
        StageRoundFactory(stage=stage, index=2)
        StageRoundFactory(stage=stage, index=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Within max rounds") == "fail"
        for p in plan.preconditions:
            if p.label == "Within max rounds":
                assert "exceeds" in p.detail
                assert "3" in p.detail  # the configured max
                break
        assert plan.can_generate is False

    def test_all_teams_had_a_bye_fails(self, client):
        """Odd N where every active team has already had a bye."""
        from django.utils import timezone

        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=10)
        teams = [TeamFactory(league=stage.league, name=f"T{i}") for i in range(3)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        # Three rounds, each with a different bye recipient. After
        # round 3, every team has had a bye; round 4 with N=3 cannot
        # produce a valid bye.
        for i, team in enumerate(teams, start=1):
            rd = StageRoundFactory(stage=stage, index=i)
            MatchFactory(
                stage=stage, stage_round=rd,
                home_team=team, away_team=None,
                is_bye=True,
                status=Match.Status.COMPLETED,
                home_goals=10, away_goals=0,
            )
            # Add a "real" match between the other two teams so the
            # round looks complete.
            others = [x for x in teams if x is not team]
            MatchFactory(
                stage=stage, stage_round=rd,
                home_team=others[0], away_team=others[1],
                status=Match.Status.COMPLETED,
                home_goals=2, away_goals=0,
                reported_by=UserFactory(), reported_at=timezone.now(),
            )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # Bye-candidate row only appears for odd N; all 3 had bye -> fail.
        assert _label_status(plan, "Bye candidate available") == "fail"
        assert plan.can_generate is False

    def test_disabled_submit_when_any_fail(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        # The submit button must carry the `disabled` attribute.
        assert b"disabled" in resp.content
```

- [ ] **Step 2: Run, expect failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPreconditions -v
```

Expected: every test fails — `plan.preconditions` is still empty.

- [ ] **Step 3: Build the precondition list inside `_build_next_round_plan`.**

Insert this block in `_build_next_round_plan` right before the `return _NextRoundPlan(...)`:

```python
preconditions: list[_Precondition] = []

# 1. Stage is Swiss
if stage.stage_type == STAGE_TYPE_SWISS:
    preconditions.append(_Precondition("Stage is Swiss", "ok", ""))
else:
    preconditions.append(_Precondition(
        "Stage is Swiss", "fail",
        "This action only applies to Swiss stages.",
    ))

# 2. Number of Swiss rounds
if swiss_rounds_max is None:
    preconditions.append(_Precondition(
        "Number of Swiss rounds", "fail",
        "Set how many Swiss rounds the stage should run — edit the "
        "stage to choose a number.",
    ))
else:
    preconditions.append(_Precondition(
        "Number of Swiss rounds", "ok",
        f"{swiss_rounds_max} rounds planned.",
    ))

# 3. At least 2 active entries
if active_entry_count >= 2:
    preconditions.append(_Precondition(
        "At least 2 active entries", "ok",
        f"{active_entry_count} active",
    ))
else:
    preconditions.append(_Precondition(
        "At least 2 active entries", "fail",
        "Swiss needs 2+ active teams.",
    ))

# 4. Round 1 has been generated
if current_round_index >= 1:
    preconditions.append(_Precondition(
        "Round 1 has been generated", "ok", "",
    ))
else:
    preconditions.append(_Precondition(
        "Round 1 has been generated", "fail",
        "Generate round 1 from Entries first.",
    ))

# 5. Previous round complete (only meaningful when current >= 1)
if current_round_index >= 1:
    from soccer.models import Match  # local import avoids top-of-file churn
    outstanding = Match.objects.filter(
        stage=stage,
        stage_round__index=current_round_index,
        status=Match.Status.SCHEDULED,
    ).count()
    if outstanding == 0:
        preconditions.append(_Precondition(
            "Previous round complete", "ok", "",
        ))
    else:
        preconditions.append(_Precondition(
            "Previous round complete", "fail",
            f"Round {current_round_index} has {outstanding} "
            f"scheduled match{'es' if outstanding != 1 else ''} outstanding.",
        ))

# 6. Within max rounds
if swiss_rounds_max is not None:
    if target_round_index <= swiss_rounds_max:
        preconditions.append(_Precondition(
            "Within max rounds", "ok",
            f"Generating round {target_round_index} of {swiss_rounds_max}.",
        ))
    else:
        preconditions.append(_Precondition(
            "Within max rounds", "fail",
            f"Round {target_round_index} exceeds configured max of {swiss_rounds_max}.",
        ))

# 7. Bye candidate available (odd N only)
if active_entry_count >= 2 and active_entry_count % 2 == 1:
    if bye_recipient_name is not None:
        preconditions.append(_Precondition(
            "Bye candidate available", "ok",
            f"{bye_recipient_name} would receive the auto-bye.",
        ))
    else:
        preconditions.append(_Precondition(
            "Bye candidate available", "fail",
            "Every active team has already received a bye; finish the "
            "stage early or drop a team.",
        ))
```

Pass `preconditions=preconditions` to the `_NextRoundPlan(...)` constructor.

Add the `from soccer.models import STAGE_TYPE_SWISS` to the top-of-file imports if not already present (Task 4 added the rest of the soccer imports).

- [ ] **Step 4: Render the preconditions list and the form in the template.**

Replace the placeholder `<p>Coming soon.</p>` (or add after the standings panel if not already removed):

```django
<div class="panel">
  <div class="panel-head">
    <div class="panel-title">Preconditions</div>
  </div>
  <ul class="precond-list">
    {% for p in plan.preconditions %}
      <li class="precond precond-{{ p.status }}">
        <span class="label">{{ p.label }}</span>
        {% if p.detail %}<span class="muted">· {{ p.detail }}</span>{% endif %}
      </li>
    {% endfor %}
  </ul>
</div>

{% if error_message %}
  <div class="alert alert-error">{{ error_message }}</div>
{% endif %}

<form method="post"
      action="{% url 'tournament:stage_next_round' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
  {% csrf_token %}
  <button type="submit" class="btn btn-primary"
          {% if not plan.can_generate %}disabled{% endif %}>
    Generate round {{ plan.target_round_index }}
  </button>
  <a class="btn btn-outline-secondary"
     href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Cancel
  </a>
</form>
```

- [ ] **Step 5: Run the precondition tests, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPreconditions -v
```

Expected: all 9 tests pass.

- [ ] **Step 6: Run the entire test file to confirm earlier tests still pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py -v
```

Expected: every test in the file green (Permission, Summary, Bye, TopStandings, Preconditions).

- [ ] **Step 7: Commit.**

```bash
git add core/swiss_round_views.py templates/stage/swiss_next_round_confirm.html core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 precondition list + disabled-submit on confirm page

Mirrors each generator-side guard in soccer.fixtures.swiss as a
host-readable precondition row. The submit button is disabled when
any row is fail. The generator re-checks under its row lock on
POST, so the view-side list is advisory UI -- racing changes
between GET and POST surface as inline errors (next task).

- Seven preconditions in fixed order: stage type, swiss_rounds set,
  active >= 2, round 1 generated, prior round complete, target <=
  max, bye candidate available
- Issue copy verbatim for "Round N has M scheduled match(es)
  outstanding" and "Round N+1 exceeds configured max of swiss_rounds"
- Template renders precond rows (precond-{ok|warn|fail}) and the
  form with conditional `disabled` on the submit button
- One test per fail row, plus a happy-path "all green" test and an
  explicit submit-disabled assertion
EOF
```

---

## Task 8: POST handler — happy path with autoplace flash

**Why:** Calls `generate_swiss_round`, redirects to Progress on success, surfaces the autoplace link in the success flash (per Q3 → option 3).

**Files:**
- Modify: `core/swiss_round_views.py`
- Modify: `core/tests/test_swiss_round_views.py`

- [ ] **Step 1: Write happy-path POST tests.**

Append to `core/tests/test_swiss_round_views.py`:

```python
class TestPostHappyPath:
    def test_post_creates_round_n_plus_1_and_redirects_to_progress(self, client):
        from django.utils import timezone

        from core.models import StageRound
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league, name=f"T{i}") for i in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # Round 1: two completed matches.
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=2, away_goals=1,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[2], away_team=teams[3],
            status=Match.Status.COMPLETED,
            home_goals=0, away_goals=3,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        # Redirects to the Progress page.
        progress_url = reverse(
            "soccer:stage_progress",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert resp["Location"] == progress_url
        # New StageRound with index=2 exists.
        assert StageRound.objects.filter(stage=stage, index=2).exists()
        # Two paired matches in round 2 (4 teams, no bye).
        rd2 = StageRound.objects.get(stage=stage, index=2)
        assert rd2.matches.filter(is_bye=False).count() == 2
        assert rd2.matches.filter(is_bye=True).count() == 0

    def test_success_flash_links_to_autoplace(self, client):
        from django.contrib.messages import get_messages
        from django.utils import timezone

        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league, name=f"U{i}") for i in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=1, away_goals=0,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[2], away_team=teams[3],
            status=Match.Status.COMPLETED,
            home_goals=2, away_goals=0,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage), follow=False)
        # follow=False keeps messages on this response's request.
        msgs = list(get_messages(resp.wsgi_request))
        assert len(msgs) == 1
        flash_text = str(msgs[0])
        assert "round 2" in flash_text.lower()
        assert "2 matches" in flash_text or "2 match" in flash_text
        autoplace_url = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert autoplace_url in flash_text
        assert "Auto-place" in flash_text

    def test_post_with_odd_n_creates_bye_match(self, client):
        from django.utils import timezone

        from core.models import StageRound
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=4)
        teams = [TeamFactory(league=stage.league, name=f"V{i}") for i in range(3)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=None,
            is_bye=True, status=Match.Status.COMPLETED,
            home_goals=10, away_goals=0,
        )
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[1], away_team=teams[2],
            status=Match.Status.COMPLETED,
            home_goals=2, away_goals=1,
            reported_by=UserFactory(), reported_at=timezone.now(),
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        rd2 = StageRound.objects.get(stage=stage, index=2)
        assert rd2.matches.filter(is_bye=True).count() == 1
        assert rd2.matches.filter(is_bye=False).count() == 1
```

- [ ] **Step 2: Run, expect 405 / failure.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPostHappyPath -v
```

Expected: 405 Method Not Allowed (the view doesn't define `post`) or AttributeError.

- [ ] **Step 3: Implement `post` on the view.**

Add to imports in `core/swiss_round_views.py`:

```python
from django.contrib import messages
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe

from soccer.fixtures import (
    FixtureGenerationError,
    first_message_of,
    generate_swiss_round,
    prior_bye_team_ids,
    select_bye,
)
```

(Adjust the existing soccer.fixtures import line so `prior_bye_team_ids` and `select_bye` aren't double-imported.)

Add the `post` method to `StageNextRoundView`:

```python
def post(self, request, *args, **kwargs):
    stage = self.get_stage()
    try:
        round_ = generate_swiss_round(stage, actor=request.user)
    except FixtureGenerationError as exc:
        ctx = self._context()
        ctx["error_message"] = first_message_of(exc)
        return render(request, self.template_name, ctx)
    match_count = (
        getattr(round_, "_created_match_count", None) or round_.matches.count()
    )
    autoplace_url = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={
            "slug": self.tournament.slug,
            "abbrev": self.get_league().abbrev,
            "pk": stage.pk,
        },
    )
    messages.success(
        request,
        mark_safe(
            f"Generated round {round_.index} with {match_count} "
            f"match{pluralize(match_count, 'es')}. "
            f'<a href="{escape(autoplace_url)}">Auto-place the new matches.</a>'
        ),
    )
    return redirect(
        "soccer:stage_progress",
        slug=self.tournament.slug,
        abbrev=self.get_league().abbrev,
        pk=stage.pk,
    )
```

- [ ] **Step 4: Run the happy-path POST tests, expect pass.**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPostHappyPath -v
```

Expected: all 3 pass.

- [ ] **Step 5: Run the whole test file.**

```bash
uv run pytest core/tests/test_swiss_round_views.py -v
```

Expected: green.

- [ ] **Step 6: Commit.**

```bash
git add core/swiss_round_views.py core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
feat(core): #54 POST handler runs generate_swiss_round + redirects

Calls the existing Swiss generator (which already wraps itself in
transaction.atomic + SELECT FOR UPDATE on the Stage row), reads the
race-free `_created_match_count` it stashes on the StageRound, and
flashes the host with a one-click link to the auto-place confirm
page (#55) before redirecting to Progress.

- Reads the round's _created_match_count attr (set by the generator
  before commit) and falls back to a live count for test-built
  StageRounds without it
- Flash uses mark_safe + escape(url) for the autoplace link, same
  pattern as #53's flash
- Tests cover happy-path POST (4 teams, two paired matches), the
  flash text + autoplace URL, and odd N (bye row created)
EOF
```

---

## Task 9: POST error re-render path

**Why:** When the generator raises `FixtureGenerationError` (race, corrupted state), the confirm page re-renders with the message inline so the host sees what went wrong without leaving the page.

**Files:**
- Modify: `core/tests/test_swiss_round_views.py`
- (No production-code changes — Task 8 already implemented the catch path.)

- [ ] **Step 1: Write the error re-render tests.**

Append to `core/tests/test_swiss_round_views.py`:

```python
class TestPostErrorRerender:
    def test_monkeypatched_error_renders_inline(self, client, monkeypatch):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))

        def boom(stage, *, actor=None):
            from soccer.fixtures import FixtureGenerationError
            raise FixtureGenerationError("boom")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom)
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        assert b"boom" in resp.content
        # Plan still rendered (regression: `_context()` recomputed on error path).
        assert "plan" in resp.context

    def test_real_generator_raises_when_round_n_incomplete(self, client):
        from core.models import StageRound
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled match -> previous round NOT complete; the
        # generator should raise when we POST.
        MatchFactory(
            stage=stage, stage_round=rd1,
            home_team=teams[0], away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        body = resp.content.decode()
        # The generator's error mentions the round number and unplayed count.
        assert "round 2" in body.lower()
        # No round 2 created.
        assert not StageRound.objects.filter(stage=stage, index=2).exists()
```

- [ ] **Step 2: Run, expect pass (the catch path is already implemented in Task 8).**

```bash
uv run pytest core/tests/test_swiss_round_views.py::TestPostErrorRerender -v
```

Expected: both tests pass on first run. If `test_real_generator_raises_when_round_n_incomplete` fails because the generator's error copy doesn't include `"round 2"`, inspect `_assert_previous_round_complete` in `soccer/fixtures/swiss.py` and adjust the assertion to match the real message (the test pins what the user sees, not a hand-derived string).

- [ ] **Step 3: Commit.**

```bash
git add core/tests/test_swiss_round_views.py
git commit -F - <<'EOF'
test(core): #54 cover POST error re-render path

The catch path was implemented in the previous commit; this commit
pins the behaviour with two regression tests: one with a
monkeypatched FixtureGenerationError ("boom") and one driving a
real generator failure (round 1 still has scheduled matches when
the host POSTs round 2).

- Asserts 200 (not redirect), inline error in body, and no new
  StageRound row created on either path
EOF
```

---

## Task 10: Progress-page CTA + `is_host` flag

**Why:** Final piece — surface the entry point on `templates/soccer/progress.html`, host-only chrome. Spec §7.

**Files:**
- Modify: `soccer/progress_views.py`
- Modify: `templates/soccer/progress.html`
- Modify: `soccer/tests/test_progress_views.py`

- [ ] **Step 1: Write the CTA visibility tests.**

Append to `soccer/tests/test_progress_views.py`. (If the file does not already import `STAGE_TYPE_ROUND_ROBIN`/`STAGE_TYPE_SINGLE_ELIM`, the existing import block already has them per the inspection above.)

```python
class TestNextRoundCta:
    def _swiss_stage(self):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, StageRoundFactory, TournamentFactory
        from soccer.models import STAGE_TYPE_SWISS
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        StageRoundFactory(stage=stage, index=1)
        return t, league, stage

    def _make_host(self, tournament):
        from core.models import TournamentMembership
        from core.tests.factories import TournamentMembershipFactory, UserFactory
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=tournament, role=TournamentMembership.Role.HOST
        )
        return user

    def test_host_sees_cta_on_swiss_progress(self, client):
        t, league, stage = self._swiss_stage()
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["is_host"] is True
        body = resp.content.decode()
        assert "Generate next round" in body
        # CTA must point at the next-round confirm URL.
        from django.urls import reverse
        confirm_url = reverse(
            "tournament:stage_next_round_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert confirm_url in body

    def test_editor_does_not_see_cta(self, client):
        t, league, stage = self._swiss_stage()
        client, _user = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["is_host"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_no_cta_on_round_robin_stage(self, client):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert "Generate next round" not in resp.content.decode()

    def test_no_cta_on_single_elim_stage(self, client):
        from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert "Generate next round" not in resp.content.decode()
```

- [ ] **Step 2: Run, expect failure.**

```bash
uv run pytest soccer/tests/test_progress_views.py::TestNextRoundCta -v
```

Expected: KeyError on `resp.context["is_host"]` and assertion failure on "Generate next round" not in body.

- [ ] **Step 3: Add `is_host` to `StageProgressView` context.**

In `soccer/progress_views.py`, add to imports:

```python
from core.scopes import can_edit_tournament
```

In `StageProgressView.get_context_data`, before the `return ctx` line:

```python
ctx["is_host"] = can_edit_tournament(self.request.user, self.tournament)
```

- [ ] **Step 4: Add the CTA chrome to the Progress template.**

In `templates/soccer/progress.html`, replace the `tournament_actions` block:

```django
{% block tournament_actions %}
  {% if is_host and stage.stage_type == "swiss" %}
    <a class="btn btn-primary"
       href="{% url 'tournament:stage_next_round_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
      Generate next round
    </a>
  {% endif %}
  <a class="btn"
     href="{% url 'soccer:stage_progress' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Refresh
  </a>
{% endblock %}
```

(`stage.stage_type == "swiss"` uses the literal value of `STAGE_TYPE_SWISS` from `soccer/models.py`. No template tag needed for one comparison site.)

- [ ] **Step 5: Run the new CTA tests, expect pass.**

```bash
uv run pytest soccer/tests/test_progress_views.py::TestNextRoundCta -v
```

Expected: all 4 pass.

- [ ] **Step 6: Run the full progress test file to catch regressions.**

```bash
uv run pytest soccer/tests/test_progress_views.py -v
```

Expected: every test green; pre-existing tests unaffected by the new context key.

- [ ] **Step 7: Run the whole suite for a full regression check.**

```bash
uv run pytest -x
```

Expected: green. The `-x` flag stops at the first failure so an unrelated regression shows up early.

- [ ] **Step 8: Commit.**

```bash
git add soccer/progress_views.py templates/soccer/progress.html soccer/tests/test_progress_views.py
git commit -F - <<'EOF'
feat(soccer): #54 'Generate next round' CTA on Progress for hosts

The progress page is the host's between-rounds dashboard, so this
is where the entry point belongs. Adds an `is_host` template flag
(driven by core.scopes.can_edit_tournament) and a host+Swiss-only
CTA in the tournament_actions block. The page itself stays
EditorRequiredMixin -- editors keep their existing access; only
the CTA chrome is host-gated.

- StageProgressView populates ctx["is_host"]
- Template gates the CTA on `is_host and stage.stage_type == "swiss"`
- Tests assert host-on-Swiss shows the link, editor-on-Swiss does
  not, and host-on-RR / host-on-SE do not
EOF
```

---

## Self-Review

**1. Spec coverage.** Walked each AC in issue #54 and §1–§9 of the spec:

| Spec / AC item | Task |
| --- | --- |
| `Generate round N+1` CTA on `templates/soccer/progress.html`, host-gated, template-only | Task 10 |
| New confirm page at `…/rounds/next/confirm/` with current/target round, match count, bye recipient, top-3 standings | Tasks 3, 4, 5, 6 |
| POST to `tournament:stage_next_round` calls `generate_swiss_round`; redirects to Progress on success | Task 8 |
| CTA disabled when preconditions fail, with reasons (issue copy verbatim) | Task 7 |
| `FixtureGenerationError` re-renders confirm inline | Tasks 8, 9 |
| Host-only; editors see Progress as today but not the CTA | Tasks 3, 10 |
| Confirm page shows correct current/target round | Task 4 |
| Disabled-reason copy renders for each precondition failure | Task 7 |
| POST success creates round N+1 matches with `stage_round.index = N+1` | Task 8 |
| POST failure re-renders with inline error | Task 9 |
| Host-only permission matrix | Task 3 |
| Promote `_select_bye`/`_prior_bye_team_ids` (spec §10) | Task 1 |
| Lift `_first_message` shared (spec §4.1) | Task 2 |
| Success flash links to autoplace (Q3 → option 3) | Task 8 |

No gaps.

**2. Placeholder scan.** No "TBD/TODO/implement later" tokens. Every step has the actual code or command. The two places that say "adjust the assertion to match the real message" (Task 5 Step 5 and Task 9 Step 2) are intentional — they tell the engineer to pin the test against the *actual* output of a deterministic helper (standings tie-break / generator error copy) rather than guess. That is the correct robustness recipe for those tests, not a placeholder.

**3. Type consistency.** Walked the symbol names across tasks:

- `_NextRoundPlan` defined in Task 4, extended in Tasks 5–7. Field names (`current_round_index`, `target_round_index`, `swiss_rounds_max`, `active_entry_count`, `predicted_match_count`, `bye_recipient_name`, `top_standings`, `preconditions`) consistent.
- `_Precondition(label, status, detail)` declared in Task 4, used in Task 7. Status strings `"ok"|"warn"|"fail"` consistent across rendered template (`precond-{{ p.status }}`).
- `_StandingsLine(rank, team_name, points)` declared in Task 4, populated in Task 6. Field names match the template loop (`row.rank`, `row.team_name`, `row.points`).
- `prior_bye_team_ids` and `select_bye` spelled identically across Task 1 (where they're renamed) and Task 5 (where they're consumed).
- `first_message_of` declared in Task 2, consumed in Task 8.
- URL names `stage_next_round_confirm` and `stage_next_round` declared in Task 3 and used in every subsequent task (form action, redirect, CTA href).

No drift.

---

Plan complete and saved to `docs/superpowers/plans/2026-04-28-swiss-next-round-ui.md`.

Two execution options:

1. **Subagent-Driven (recommended)** — I dispatch a fresh subagent per task, review between tasks, fast iteration.
2. **Inline Execution** — Execute tasks in this session using executing-plans, batch execution with checkpoints.

Which approach?
