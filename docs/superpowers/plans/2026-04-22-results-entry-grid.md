# Results-entry grid implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a Django HTML grid at `/t/<slug>/matches/enter/` for editors to rapid-enter match results, with per-row CAS via a JSON endpoint, a 60-second client-side ghost list, keyboard-driven submit, and the #27 dashboard stopgap removed.

**Architecture:** Two new Django views (`MatchResultsEntryView` GET page, `MatchResultJSONView` POST endpoint). One new JS module. No service-layer extraction; the JSON view inlines the CAS pipeline that `MatchEditView` uses. No HTMX.

**Tech Stack:** Django 6.0 · Python 3.14 · pytest-django · factory-boy · vanilla JS (no frameworks). Project uses `uv`.

**Spec:** `docs/superpowers/specs/2026-04-22-results-entry-grid-design.md`.

---

## File structure

**New files:**

- `templates/soccer/match_results_entry.html` — the grid page.
- `static/js/match_results_entry.js` — submit interceptor + 60s ghost list.
- `soccer/tests/test_match_results_entry.py` — one test module for both new views and the JS smoke test.

**Modified files:**

- `soccer/urls.py` — add two routes.
- `soccer/views.py` — append `MatchResultsEntryView`, `MatchResultJSONView`. Keep `MatchEditView` untouched.
- `core/tournament_views.py` — drop `recent_scheduled_matches` and `results_entry_enabled`; add a `can_enter_results` boolean to the dashboard context.
- `templates/tournament/dashboard.html` — replace the stopgap `{% if results_entry_enabled %}` panel with a single "Enter results →" CTA for editors.
- `core/tests/test_tournament_views.py` — delete the three stopgap tests; add a single CTA-visibility test.

---

## Task 1: Add URL routes and reversal tests

**Files:**
- Modify: `soccer/urls.py`
- Modify: `soccer/tests/test_match_results_entry.py` *(new file — create it in this task)*

- [ ] **Step 1: Write failing URL-reversal tests**

Create `soccer/tests/test_match_results_entry.py` with:

```python
"""Integration tests for the results-entry grid (#28)."""

from urllib.parse import quote

import pytest
from django.urls import reverse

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


_URL_SAFE = "!$&'()*+,;=/~:@"


def _tournament_with_match(public=True):
    tournament = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.SCHEDULED,
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


class TestResultsEntryURLs:
    def test_grid_url_reverses(self):
        tournament, _ = _tournament_with_match()
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        assert url == f"/t/{tournament.slug}/matches/enter/"

    def test_result_json_url_reverses(self):
        tournament, match = _tournament_with_match()
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        expected = (
            f"/t/{tournament.slug}/matches/"
            f"{quote(match.code, safe=_URL_SAFE)}/result.json"
        )
        assert url == expected
```

- [ ] **Step 2: Run tests — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py -v`
Expected: FAIL with `NoReverseMatch: Reverse for 'results_entry' not found` (and similarly for `match_result_json`).

- [ ] **Step 3: Add the URL routes**

Edit `soccer/urls.py` — append to the `urlpatterns` list:

```python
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
```

- [ ] **Step 4: Add view stubs so the URLconf imports cleanly**

Append to `soccer/views.py`:

```python
class MatchResultsEntryView(EditorRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        raise NotImplementedError


class MatchResultJSONView(EditorRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        raise NotImplementedError
```

- [ ] **Step 5: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestResultsEntryURLs -v`
Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add soccer/urls.py soccer/views.py soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 add results-entry grid URL routes

Wire matches/enter/ and matches/<code>/result.json to stub views.
Stubs raise NotImplementedError; subsequent tasks fill the bodies.
EOF
```

---

## Task 2: Grid view renders for editor (happy path)

**Files:**
- Modify: `soccer/views.py` (`MatchResultsEntryView`)
- Create: `templates/soccer/match_results_entry.html`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a failing test for the grid's editor-visible render**

Append to `soccer/tests/test_match_results_entry.py`:

```python
class TestGridGet:
    def test_editor_sees_scheduled_match(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 200
        assert match.code.encode() in response.content
        # Row carries submit URL + hidden version.
        submit_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert f'data-submit-url="{submit_url}"'.encode() in response.content
        assert b'name="version"' in response.content

    def test_non_scheduled_matches_excluded(self, client):
        tournament, scheduled = _tournament_with_match()
        league = scheduled.stage.league
        completed = MatchFactory(
            stage=scheduled.stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
        )
        Match.objects.filter(pk=completed.pk).update(status=Match.Status.COMPLETED)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert scheduled.code.encode() in response.content
        assert completed.code.encode() not in response.content
```

- [ ] **Step 2: Run tests — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestGridGet -v`
Expected: FAIL — `NotImplementedError` raised.

- [ ] **Step 3: Implement the GET handler**

Replace the `MatchResultsEntryView` stub in `soccer/views.py`:

```python
class MatchResultsEntryView(EditorRequiredMixin, View):
    """Editor cockpit — table of scheduled matches with inline submit forms.

    The view itself only assembles the queryset + filter choices; the
    per-row submit happens via POST to MatchResultJSONView and is
    intercepted by static/js/match_results_entry.js. Matches with
    unresolved placeholders (home_team_id / away_team_id is NULL) are
    rendered inert — the template hides the form wrapper and shows
    an "Open" link to the full edit view.
    """

    def get(self, request, *args, **kwargs):
        rows = list(
            Match.objects.filter(
                stage__league__tournament=self.tournament,
                status=Match.Status.SCHEDULED,
            )
            .select_related("home_team", "away_team", "venue", "stage__league")
            .order_by("scheduled_start", "stage__order", "sequence")
        )
        for m in rows:
            m.is_submittable = bool(m.home_team_id and m.away_team_id)
        return render(
            request,
            "soccer/match_results_entry.html",
            {"tournament": self.tournament, "rows": rows},
        )
```

- [ ] **Step 4: Create the template**

Create `templates/soccer/match_results_entry.html`:

```html
{% extends "base.html" %}
{% load static %}

{% block main_head %}
  <h1>Enter results</h1>
{% endblock %}

{% block content %}
<noscript>
  <div class="alert alert-warning">
    This page needs JavaScript for inline entry. Open each match via its
    match code page to submit a result.
  </div>
</noscript>

<table class="table table-sm mre-table">
  <thead>
    <tr>
      <th scope="col">Code</th>
      <th scope="col">League</th>
      <th scope="col">Home</th>
      <th scope="col">Score</th>
      <th scope="col">Away</th>
      <th scope="col">When / where</th>
      <th scope="col">Status</th>
    </tr>
  </thead>
  <tbody>
    {% for m in rows %}
      <tr class="mre-tr">
        <th scope="row"><span class="lg-code">{{ m.code }}</span></th>
        <td><small>{{ m.stage.league.abbrev }}</small></td>
        {% if m.is_submittable %}
          <td>{{ m.home_team.name }}</td>
          <td>
            <form class="mre-row"
                  data-submit-url="{% url 'soccer:match_result_json' slug=tournament.slug code=m.code %}"
                  data-edit-url="{% url 'soccer:match_edit' slug=tournament.slug code=m.code %}">
              <div class="input-group input-group-lg match-stepper">
                <button type="button" class="btn btn-outline-secondary js-stepper-dec">−</button>
                <input type="number" inputmode="numeric" min="0" name="home_goals"
                       class="form-control match-stepper-input" required>
                <button type="button" class="btn btn-outline-secondary js-stepper-inc">+</button>
              </div>
              <span class="mre-sep">:</span>
              <div class="input-group input-group-lg match-stepper">
                <button type="button" class="btn btn-outline-secondary js-stepper-dec">−</button>
                <input type="number" inputmode="numeric" min="0" name="away_goals"
                       class="form-control match-stepper-input" required>
                <button type="button" class="btn btn-outline-secondary js-stepper-inc">+</button>
              </div>
              <input type="hidden" name="version" value="{{ m.version }}">
              <button type="submit" class="btn btn-primary">Save</button>
            </form>
          </td>
          <td>{{ m.away_team.name }}</td>
        {% else %}
          <td class="text-muted">{{ m.home_placeholder|default:"—" }}</td>
          <td class="text-muted">—</td>
          <td class="text-muted">{{ m.away_placeholder|default:"—" }}</td>
        {% endif %}
        <td>
          <small class="text-muted">
            {{ m.scheduled_start|date:"H:i"|default:"TBA" }}
            · {{ m.venue.name|default:"—" }}
          </small>
        </td>
        <td class="mre-status" role="status">
          {% if not m.is_submittable %}
            <a href="{% url 'soccer:match_edit' slug=tournament.slug code=m.code %}">Open</a>
          {% endif %}
        </td>
      </tr>
    {% empty %}
      <tr>
        <td colspan="7" class="text-muted text-center">
          No scheduled matches match these filters.
        </td>
      </tr>
    {% endfor %}
  </tbody>
</table>

<ul id="mre-ghost" class="mre-ghost" aria-live="polite"></ul>

<script src="{% static 'js/match_stepper.js' %}" defer></script>
<script src="{% static 'js/match_results_entry.js' %}" defer></script>
{% endblock %}
```

- [ ] **Step 5: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestGridGet -v`
Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add soccer/views.py templates/soccer/match_results_entry.html soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 render results-entry grid for editors

GET /t/<slug>/matches/enter/ lists scheduled matches with an inline
mini-form per row. Non-scheduled matches are excluded. Rows carry
data-submit-url + hidden version for the forthcoming JS submit path.
EOF
```

---

## Task 3: Grid permissions

**Files:**
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write failing permission tests**

Append to `soccer/tests/test_match_results_entry.py`:

```python
class TestGridPermissions:
    def test_anonymous_public_redirects_to_login(self, client):
        tournament, _ = _tournament_with_match(public=True)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_anonymous_private_404s(self, client):
        tournament, _ = _tournament_with_match(public=False)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 404

    def test_member_not_editor_forbidden(self, client):
        tournament, _ = _tournament_with_match()
        viewer = UserFactory()
        TournamentMembershipFactory(
            user=viewer, tournament=tournament, role="viewer"
        )
        client.force_login(viewer)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 403
```

- [ ] **Step 2: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestGridPermissions -v`
Expected: 3 passed (the `EditorRequiredMixin` already enforces these; the tests are here to freeze the contract).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
test(soccer): #28 freeze grid permission contract

Lock EditorRequiredMixin semantics for the grid: public anon →
login redirect, private anon → 404, member-but-not-editor → 403.
EOF
```

---

## Task 4: Grid filters (league / venue / date) with default date=today

**Files:**
- Modify: `soccer/views.py` (`MatchResultsEntryView`)
- Modify: `templates/soccer/match_results_entry.html`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write failing filter tests**

Append to `soccer/tests/test_match_results_entry.py`:

```python
import datetime as _dt
from django.utils import timezone as _tz


def _today_in(tournament):
    return _tz.now().astimezone(_tz.get_current_timezone()).date()


class TestGridFilters:
    def test_filter_by_league(self, client):
        tournament, a = _tournament_with_match()
        other_league = LeagueFactory(tournament=tournament, abbrev="OTHER")
        other_stage = StageFactory(league=other_league)
        b = MatchFactory(
            stage=other_stage,
            home_team=TeamFactory(league=other_league),
            away_team=TeamFactory(league=other_league),
            status=Match.Status.SCHEDULED,
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"league": a.stage.league.abbrev, "date": "all"})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_filter_by_venue(self, client):
        tournament, a = _tournament_with_match()
        from core.tests.factories import VenueFactory
        venue = VenueFactory(tournament=tournament)
        Match.objects.filter(pk=a.pk).update(venue=venue)
        b = MatchFactory(
            stage=a.stage,
            home_team=TeamFactory(league=a.stage.league),
            away_team=TeamFactory(league=a.stage.league),
            status=Match.Status.SCHEDULED,
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"venue": venue.id, "date": "all"})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_filter_by_date(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        b = MatchFactory(
            stage=a.stage,
            home_team=TeamFactory(league=a.stage.league),
            away_team=TeamFactory(league=a.stage.league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": today.isoformat()})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_invalid_date_silently_dropped(self, client):
        tournament, a = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": "bogus"})
        assert response.status_code == 200
        assert a.code.encode() in response.content

    def test_default_date_is_today(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        # `a` is not today → excluded by the default filter.
        assert a.code.encode() not in response.content

    def test_date_all_bypasses_default(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": "all"})
        assert a.code.encode() in response.content
```

- [ ] **Step 2: Run tests — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestGridFilters -v`
Expected: several FAILs — the view does not read filters yet.

- [ ] **Step 3: Implement filter parsing**

Replace the `MatchResultsEntryView.get` body in `soccer/views.py` with:

```python
    def get(self, request, *args, **kwargs):
        tournament = self.tournament
        qs = (
            Match.objects.filter(
                stage__league__tournament=tournament,
                status=Match.Status.SCHEDULED,
            )
            .select_related("home_team", "away_team", "venue", "stage__league")
            .order_by("scheduled_start", "stage__order", "sequence")
        )

        league = request.GET.get("league") or ""
        venue_raw = request.GET.get("venue") or ""
        date_raw = request.GET.get("date")  # distinguish "absent" from "all"
        active_filters = False

        if league:
            qs = qs.filter(stage__league__abbrev=league)
            active_filters = True

        venue_id = None
        if venue_raw:
            try:
                venue_id = int(venue_raw)
            except ValueError:
                venue_id = None
        if venue_id is not None:
            qs = qs.filter(venue_id=venue_id)
            active_filters = True

        # Date handling:
        #   absent → default to today(tournament tz)
        #   "all"  → no date filter
        #   ISO   → that date
        #   junk  → default to today (treat as absent)
        tz = timezone.get_current_timezone()
        today = timezone.now().astimezone(tz).date()
        effective_date = None
        if date_raw is None or date_raw == "":
            effective_date = today
            date_value = today.isoformat()
        elif date_raw == "all":
            effective_date = None
            date_value = "all"
            active_filters = True
        else:
            try:
                effective_date = datetime.date.fromisoformat(date_raw)
                date_value = effective_date.isoformat()
                if effective_date != today:
                    active_filters = True
            except ValueError:
                effective_date = today
                date_value = today.isoformat()

        if effective_date is not None:
            day_start = timezone.make_aware(
                datetime.datetime.combine(effective_date, datetime.time.min), tz
            )
            day_end = day_start + datetime.timedelta(days=1)
            qs = qs.filter(scheduled_start__gte=day_start, scheduled_start__lt=day_end)

        rows = list(qs)
        for m in rows:
            m.is_submittable = bool(m.home_team_id and m.away_team_id)

        return render(
            request,
            "soccer/match_results_entry.html",
            {
                "tournament": tournament,
                "rows": rows,
                "leagues": tournament.leagues.order_by("order", "name"),
                "venues": tournament.venues.order_by("name"),
                "filter_league": league,
                "filter_venue": venue_id,
                "filter_date": date_value,
                "active_filters": active_filters,
            },
        )
```

Add this import near the top of `soccer/views.py` (below the existing `import copy`):

```python
import datetime
```

- [ ] **Step 4: Render the filter bar in the template**

Insert this block into `templates/soccer/match_results_entry.html` between the `<noscript>` block and the `<table>`:

```html
<form method="get" class="mre-filters panel p-2 mb-3">
  <label>
    League
    <select name="league">
      <option value="">All</option>
      {% for lg in leagues %}
        <option value="{{ lg.abbrev }}" {% if lg.abbrev == filter_league %}selected{% endif %}>
          {{ lg.abbrev }} — {{ lg.name }}
        </option>
      {% endfor %}
    </select>
  </label>
  <label>
    Venue
    <select name="venue">
      <option value="">All</option>
      {% for v in venues %}
        <option value="{{ v.id }}" {% if v.id == filter_venue %}selected{% endif %}>
          {{ v.name }}
        </option>
      {% endfor %}
    </select>
  </label>
  <label>
    Date
    <input type="date" name="date"
           value="{% if filter_date != 'all' %}{{ filter_date }}{% endif %}">
  </label>
  <button type="submit" class="btn btn-sm btn-secondary">Filter</button>
  <button type="submit" name="date" value="all" class="btn btn-sm btn-link">All dates</button>
  {% if active_filters %}
    <a href="{% url 'soccer:results_entry' slug=tournament.slug %}?date=all"
       class="btn btn-sm btn-link">Clear filters</a>
  {% endif %}
</form>
```

- [ ] **Step 5: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestGridFilters -v`
Expected: 6 passed.

- [ ] **Step 6: Commit**

```bash
git add soccer/views.py templates/soccer/match_results_entry.html soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 add league/venue/date filters to results-entry grid

Query-string driven filters; invalid values silently dropped. Date
defaults to today (tournament tz); `?date=all` bypasses the default
and shows every scheduled match. League / venue defaults to "all".
A "Clear filters" link appears when any non-default filter is active.
EOF
```

---

## Task 5: JSON endpoint — happy path

**Files:**
- Modify: `soccer/views.py` (`MatchResultJSONView`)
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a failing happy-path test**

Append to `soccer/tests/test_match_results_entry.py`:

```python
import json as _json


def _post_json(client, url, body):
    # Django's test client sets csrftoken automatically when enforce_csrf_checks
    # is False (default), so no X-CSRFToken header is required for the happy path.
    return client.post(url, data=_json.dumps(body), content_type="application/json")


class TestJSONHappyPath:
    def test_completes_match_and_returns_json(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": 3, "away_goals": 1, "version": match.version},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["code"] == match.code
        assert body["home_goals"] == 3
        assert body["away_goals"] == 1
        assert body["version"] == match.version + 1
        assert body["propagation_failed"] is False

        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3
        assert match.away_goals == 1
        assert match.reported_by == editor
        assert match.reported_at is not None
```

- [ ] **Step 2: Run the test — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONHappyPath -v`
Expected: FAIL — `NotImplementedError`.

- [ ] **Step 3: Implement the happy path of `MatchResultJSONView`**

Replace the `MatchResultJSONView` stub with:

```python
class MatchResultJSONView(EditorRequiredMixin, View):
    """Per-row CAS endpoint for the results-entry grid (#28).

    POST only. Accepts JSON or form-encoded body with
    `{home_goals, away_goals, version, comment?}`. Completes the
    match (status=COMPLETED). Forfeit / cancel / reopen are
    intentionally unavailable here — those flows stay on /edit/.
    """

    def _parse_body(self, request):
        if request.content_type == "application/json":
            try:
                raw = json.loads(request.body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                return None
            if not isinstance(raw, dict):
                return None
            return raw
        return request.POST

    def _get_match(self):
        return get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def post(self, request, *args, **kwargs):
        match = self._get_match()
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": self.tournament.slug, "code": match.code},
        )

        body = self._parse_body(request)
        if body is None:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": {"__all__": ["malformed body"]}},
                status=422,
            )

        errors = {}
        hg = _coerce_nonneg_int(body.get("home_goals"), "home_goals", errors)
        ag = _coerce_nonneg_int(body.get("away_goals"), "away_goals", errors)
        submitted_version = _coerce_nonneg_int(body.get("version"), "version", errors)
        if errors:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": errors}, status=422
            )

        comment = (body.get("comment") or "").strip()[:2000]

        payload = {
            "status": Match.Status.COMPLETED,
            "home_goals": hg,
            "away_goals": ag,
            "comment": comment,
            "reported_by": request.user,
            "reported_at": timezone.now(),
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }
        hp, ap = Match.auto_points_for(hg, ag, self.tournament)
        payload["home_points"] = hp
        payload["away_points"] = ap

        _diff_fields = [
            "status", "home_goals", "away_goals",
            "home_points", "away_points", "comment",
            "reported_by_id", "reported_at",
            "version", "updated_at",
        ]
        pre_cas = {f: getattr(match, f) for f in _diff_fields}

        with transaction.atomic():
            updated = Match.objects.filter(
                pk=match.pk, version=submitted_version
            ).update(**payload)
            if updated == 1:
                match.refresh_from_db()
                changes = {
                    f: [str(pre_cas[f]), str(getattr(match, f))]
                    for f in _diff_fields
                    if pre_cas[f] != getattr(match, f)
                }
                LogEntry.objects.log_create(
                    match,
                    action=LogEntry.Action.UPDATE,
                    actor=request.user,
                    changes=changes,
                )

        if updated != 1:
            # Conflict path — implemented in Task 6.
            raise NotImplementedError

        # Best-effort downstream propagation (implemented in Task 8).
        propagation_failed = False

        return JsonResponse(
            {
                "ok": True,
                "code": match.code,
                "home_goals": match.home_goals,
                "away_goals": match.away_goals,
                "home_points": match.home_points,
                "away_points": match.away_points,
                "version": match.version,
                "propagation_failed": propagation_failed,
            },
            status=200,
        )
```

Add these near the top of `soccer/views.py` (augment existing imports):

```python
import json
from django.http import JsonResponse
from django.urls import reverse
```

And, at module level after the existing `TERMINAL_STATUSES` constant, add the coercion helper:

```python
def _coerce_nonneg_int(value, field, errors):
    """Parse a non-negative int; on failure record a field error and return None."""
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        errors[field] = ["must be a non-negative integer"]
        return None
    if n < 0:
        errors[field] = ["must be >= 0"]
        return None
    return n
```

- [ ] **Step 4: Run the test — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONHappyPath -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 JSON endpoint happy path for result entry

POST /t/<slug>/matches/<code>/result.json completes a scheduled
match via per-row CAS, auto-fills points, and returns the new row
state as JSON. Conflict / terminal / propagation paths stubbed for
subsequent tasks.
EOF
```

---

## Task 6: JSON endpoint — stale version returns 409 conflict

**Files:**
- Modify: `soccer/views.py`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a failing conflict test**

Append:

```python
class TestJSONConflict:
    def test_stale_version_returns_409(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        # First submit commits and bumps version.
        _post_json(client, url, {"home_goals": 1, "away_goals": 0, "version": match.version})
        # Second submit reuses the stale version.
        response = _post_json(
            client,
            url,
            {"home_goals": 5, "away_goals": 5, "version": match.version},
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["reason"] == "conflict"
        assert body["edit_url"].endswith(f"/matches/{match.code}/edit/")
        assert body["current"]["version"] == match.version + 1
        # Refusal did not change the DB.
        match.refresh_from_db()
        assert match.home_goals == 1
        assert match.away_goals == 0
```

- [ ] **Step 2: Run the test — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONConflict -v`
Expected: FAIL (current stub raises `NotImplementedError` on conflict).

- [ ] **Step 3: Implement the conflict branch**

In `MatchResultJSONView.post`, replace the `raise NotImplementedError` block with:

```python
        if updated != 1:
            current = Match.objects.get(pk=match.pk)
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "conflict",
                    "edit_url": edit_url,
                    "current": {
                        "status": current.status,
                        "home_goals": current.home_goals,
                        "away_goals": current.away_goals,
                        "version": current.version,
                    },
                },
                status=409,
            )
```

- [ ] **Step 4: Run the test — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONConflict -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 409 conflict path for JSON result endpoint

Stale submitted_version returns JSON with current row state +
edit_url for the full /edit/ resolution UX.
EOF
```

---

## Task 7: JSON endpoint — terminal match returns 409 terminal

**Files:**
- Modify: `soccer/views.py`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a failing test**

Append:

```python
class TestJSONTerminal:
    def test_cancelled_match_returns_409_terminal(self, client):
        tournament, match = _tournament_with_match()
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 1, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["reason"] == "terminal"
        assert body["edit_url"].endswith(f"/matches/{match.code}/edit/")
```

- [ ] **Step 2: Run the test — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONTerminal -v`
Expected: FAIL — the terminal check is not yet present.

- [ ] **Step 3: Add the terminal short-circuit**

Insert these lines in `MatchResultJSONView.post`, immediately after the `edit_url = reverse(...)` line:

```python
        if match.status in TERMINAL_STATUSES:
            return JsonResponse(
                {"ok": False, "reason": "terminal", "edit_url": edit_url},
                status=409,
            )
```

- [ ] **Step 4: Run the test — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONTerminal -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 refuse JSON submits on terminal matches

Respond 409 with reason="terminal" + edit_url when the target
match is cancelled or withdrawn_forfeit.
EOF
```

---

## Task 8: JSON endpoint — invalid input returns 422 + propagation handling

**Files:**
- Modify: `soccer/views.py`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write failing tests**

Append:

```python
import pytest as _pytest


class TestJSONInvalid:
    @_pytest.mark.parametrize(
        "body,expected_field",
        [
            ({"home_goals": -1, "away_goals": 0, "version": 0}, "home_goals"),
            ({"home_goals": 0, "away_goals": "x", "version": 0}, "away_goals"),
            ({"home_goals": 0, "away_goals": 0}, "version"),
            ({"home_goals": None, "away_goals": 0, "version": 0}, "home_goals"),
        ],
    )
    def test_invalid_input_returns_422(self, client, body, expected_field):
        tournament, match = _tournament_with_match()
        body = dict(body)
        # Patch "version" to the real value where the case provides one so
        # the test isolates the specific field we care about.
        if body.get("version") == 0 and "version" in body:
            body["version"] = match.version
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(client, url, body)
        assert response.status_code == 422
        payload = response.json()
        assert payload["ok"] is False
        assert payload["reason"] == "invalid"
        assert expected_field in payload["errors"]

    def test_malformed_json_returns_422(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.post(url, data="not json", content_type="application/json")
        assert response.status_code == 422
        assert response.json()["reason"] == "invalid"


class TestJSONPropagation:
    def test_propagation_failure_still_commits(self, client, monkeypatch):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)

        def _boom(*args, **kwargs):
            raise RuntimeError("downstream exploded")

        import soccer.views as views_module
        monkeypatch.setattr(
            views_module, "resolve_downstream_placeholders", _boom
        )

        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 2, "away_goals": 2, "version": match.version}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["propagation_failed"] is True
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
```

- [ ] **Step 2: Run tests — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONInvalid soccer/tests/test_match_results_entry.py::TestJSONPropagation -v`
Expected: mostly PASS for `TestJSONInvalid` (422 path already implemented) except the `test_malformed_json_returns_422` case. FAIL for `TestJSONPropagation` because the resolver is not called yet.

- [ ] **Step 3: Wire up the malformed-JSON path**

The `_parse_body` helper already returns `None` on JSON decode error; the main handler already turns that into a 422. Re-run the tests to confirm the malformed-JSON case now passes. No code change needed.

- [ ] **Step 4: Wire up the post-commit propagation**

In `MatchResultJSONView.post`, replace the line `propagation_failed = False` plus the surrounding block (everything after the `if updated != 1:` conflict branch, before the `return JsonResponse(...)` success line) with:

```python
        propagation_failed = False
        try:
            with transaction.atomic():
                resolve_downstream_placeholders(match, actor=request.user)
        except Exception:
            logger.exception(
                "Downstream placeholder resolution failed for feeder %s",
                match.code,
            )
            propagation_failed = True
```

- [ ] **Step 5: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONInvalid soccer/tests/test_match_results_entry.py::TestJSONPropagation -v`
Expected: 5 passed.

- [ ] **Step 6: Commit**

```bash
git add soccer/views.py soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 422 invalid-input and best-effort propagation

Reject negative/non-int/missing goals + version with HTTP 422 and a
per-field errors dict. Downstream placeholder resolution runs
post-commit in its own atomic(); failures log + flip
propagation_failed in the success response (no rollback of the
feeder result).
EOF
```

---

## Task 9: JSON endpoint — permissions and CSRF

**Files:**
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write failing permission + CSRF tests**

Append:

```python
class TestJSONPermissions:
    def test_anonymous_public_redirects_to_login(self, client):
        tournament, match = _tournament_with_match(public=True)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 302

    def test_anonymous_private_404s(self, client):
        tournament, match = _tournament_with_match(public=False)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 404

    def test_member_not_editor_forbidden(self, client):
        tournament, match = _tournament_with_match()
        viewer = UserFactory()
        TournamentMembershipFactory(
            user=viewer, tournament=tournament, role="viewer"
        )
        client.force_login(viewer)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 403

    def test_csrf_required(self):
        from django.test import Client
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        enforce_client = Client(enforce_csrf_checks=True)
        enforce_client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = enforce_client.post(
            url,
            data=_json.dumps(
                {"home_goals": 1, "away_goals": 0, "version": match.version}
            ),
            content_type="application/json",
        )
        assert response.status_code == 403
```

- [ ] **Step 2: Run tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestJSONPermissions -v`
Expected: 4 passed (`EditorRequiredMixin` + Django's CSRF middleware already enforce these; tests freeze the contract).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
test(soccer): #28 freeze JSON endpoint permission + CSRF contract

Anon/public → 302, anon/private → 404, non-editor member → 403,
missing CSRF → 403.
EOF
```

---

## Task 10: Client JS — submit interception + ghost list + focus flow

**Files:**
- Create: `static/js/match_results_entry.js`
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a JS content smoke test**

Append:

```python
class TestResultsEntryJS:
    def test_js_wires_expected_events(self):
        from pathlib import Path
        path = Path("static/js/match_results_entry.js")
        src = path.read_text(encoding="utf-8")
        # Submit interception.
        assert 'addEventListener("submit"' in src
        # CSRF header from cookie.
        assert "X-CSRFToken" in src
        assert "csrftoken" in src
        # 60-second ghost timer.
        assert "60000" in src
        # Enter-submits shortcut.
        assert 'key === "Enter"' in src or "'Enter'" in src
        # Focus next row.
        assert ".focus(" in src
```

- [ ] **Step 2: Run the test — expect failure**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestResultsEntryJS -v`
Expected: FAIL — file does not exist.

- [ ] **Step 3: Write the JS module**

Create `static/js/match_results_entry.js`:

```js
/*
 * Results-entry grid (#28): per-row submit interception, 60s ghost
 * list, Enter-moves-to-next-row. Vanilla JS, no dependencies. The
 * ".match-stepper" +/- buttons are handled by match_stepper.js;
 * this module only concerns itself with the row submit lifecycle.
 */
(function () {
  "use strict";

  function getCookie(name) {
    var m = document.cookie.match(
      new RegExp("(?:^|; )" + name + "=([^;]*)")
    );
    return m ? decodeURIComponent(m[1]) : "";
  }

  function fillStatus(row, html) {
    var tr = row.closest("tr");
    if (!tr) return;
    var cell = tr.querySelector(".mre-status");
    if (cell) cell.innerHTML = html;
  }

  function disableRow(row) {
    row.querySelectorAll("input, button").forEach(function (el) {
      el.disabled = true;
    });
  }

  function prependGhost(code, homeGoals, awayGoals, editUrl, propagationFailed) {
    var list = document.getElementById("mre-ghost");
    if (!list) return;
    var li = document.createElement("li");
    li.className = "mre-ghost-item";
    li.innerHTML =
      '<span class="lg-code">' + code + "</span> " +
      '<strong>' + homeGoals + " : " + awayGoals + "</strong> " +
      '<a href="' + editUrl + '">Edit</a> ' +
      '<span class="mre-countdown">60s</span>' +
      (propagationFailed
        ? ' <span class="mre-warn">⚠ downstream propagation failed</span>'
        : "");
    list.insertBefore(li, list.firstChild);
    var seconds = 60;
    var countdown = li.querySelector(".mre-countdown");
    var tick = setInterval(function () {
      seconds -= 1;
      if (countdown) countdown.textContent = seconds + "s";
      if (seconds <= 0) {
        clearInterval(tick);
        if (li.parentNode) li.parentNode.removeChild(li);
      }
    }, 1000);
    setTimeout(function () {
      clearInterval(tick);
      if (li.parentNode) li.parentNode.removeChild(li);
    }, 60000);
  }

  function focusNextRow(row) {
    var tr = row.closest("tr");
    if (!tr) return;
    var next = tr.nextElementSibling;
    while (next) {
      var input = next.querySelector('input[type="number"]');
      if (input) {
        input.focus();
        return;
      }
      next = next.nextElementSibling;
    }
  }

  function renderFieldErrors(row, errors) {
    var lines = Object.keys(errors).map(function (field) {
      return field + ": " + errors[field].join(", ");
    });
    fillStatus(row, lines.map(function (l) {
      return '<div class="mre-error">' + l + "</div>";
    }).join(""));
    var first = Object.keys(errors)[0];
    if (first) {
      var input = row.querySelector('[name="' + first + '"]');
      if (input && typeof input.focus === "function") input.focus();
    }
  }

  function handleResponse(row, status, body) {
    if (status === 200 && body && body.ok) {
      var editUrl = row.dataset.editUrl;
      var tr = row.closest("tr");
      prependGhost(
        body.code,
        body.home_goals,
        body.away_goals,
        editUrl,
        !!body.propagation_failed
      );
      focusNextRow(row);
      if (tr && tr.parentNode) tr.parentNode.removeChild(tr);
      return;
    }
    if (status === 409 && body && body.reason === "conflict") {
      disableRow(row);
      fillStatus(row,
        "⚠ Updated elsewhere. " +
        '<a href="' + body.edit_url + '">Resolve</a>.');
      return;
    }
    if (status === 409 && body && body.reason === "terminal") {
      disableRow(row);
      fillStatus(row,
        "Match is terminal. " +
        '<a href="' + body.edit_url + '">Open</a>.');
      return;
    }
    if (status === 422 && body && body.errors) {
      renderFieldErrors(row, body.errors);
      return;
    }
    fillStatus(row, '<div class="mre-error">Unexpected response.</div>');
  }

  function submitRow(row) {
    var url = row.dataset.submitUrl;
    var hg = row.querySelector('[name="home_goals"]').value;
    var ag = row.querySelector('[name="away_goals"]').value;
    var version = row.querySelector('[name="version"]').value;
    var body = JSON.stringify({
      home_goals: Number(hg),
      away_goals: Number(ag),
      version: Number(version),
    });
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCookie("csrftoken"),
        "Accept": "application/json",
      },
      body: body,
    })
      .then(function (res) {
        return res.json().then(function (json) {
          return { status: res.status, body: json };
        }).catch(function () {
          return { status: res.status, body: null };
        });
      })
      .then(function (r) { handleResponse(row, r.status, r.body); })
      .catch(function () {
        fillStatus(row,
          '<div class="mre-error">Network error — try again.</div>');
      });
  }

  function wire() {
    document.querySelectorAll("form.mre-row").forEach(function (row) {
      row.addEventListener("submit", function (event) {
        event.preventDefault();
        submitRow(row);
      });
    });
    var table = document.querySelector(".mre-table");
    if (table) {
      table.addEventListener("keydown", function (event) {
        if (event.key === "Enter" &&
            event.target &&
            event.target.matches('input[type="number"]')) {
          var form = event.target.closest("form.mre-row");
          if (form) {
            event.preventDefault();
            form.requestSubmit();
          }
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
```

- [ ] **Step 4: Run the test — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestResultsEntryJS -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add static/js/match_results_entry.js soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
feat(soccer): #28 client JS for results-entry grid

Single IIFE, ~150 lines. Intercepts row submits, fetches the JSON
endpoint with X-CSRFToken from cookie, branches on 200/409/422,
prepends ghost items with a 60s self-removal timer, and hops focus
to the next row on success. Enter inside a number input triggers
form submit.
EOF
```

---

## Task 11: Remove #27 stopgap; add dashboard CTA

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `templates/tournament/dashboard.html`
- Modify: `core/tests/test_tournament_views.py`

- [ ] **Step 1: Inspect the existing stopgap tests**

Run: `uv run pytest core/tests/test_tournament_views.py -v -k "scheduled or jump_to_code or enter"`

Note the test names that exercise the stopgap panel. Expected candidates (confirm by reading the file):
- `test_editor_sees_recent_scheduled_matches`
- `test_dashboard_jump_to_code_*` (if present in this module)
- any test asserting the "Enter a result" copy

- [ ] **Step 2: Delete the obsolete tests**

Open `core/tests/test_tournament_views.py` and remove:
- The test method(s) identified in Step 1 that exercise the stopgap
  panel (the "Enter a result" copy assertion, the recent-scheduled-
  matches list assertion, and any jump-to-code behaviour asserted
  through the dashboard).
- Any helper-only imports whose last user was a deleted test.

Leave unrelated tests alone.

- [ ] **Step 3: Write a new CTA-visibility test**

Append to `core/tests/test_tournament_views.py`:

```python
class TestDashboardResultsEntryCTA:
    def test_editor_sees_cta(self, client):
        from core.tests.factories import (
            TournamentFactory,
            TournamentMembershipFactory,
            UserFactory,
        )
        from django.urls import reverse
        tournament = TournamentFactory(is_public=True)
        editor = UserFactory()
        TournamentMembershipFactory(
            user=editor, tournament=tournament, role="editor"
        )
        client.force_login(editor)
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        response = client.get(url)
        expected_href = reverse(
            "soccer:results_entry", kwargs={"slug": tournament.slug}
        )
        assert expected_href.encode() in response.content

    def test_viewer_does_not_see_cta(self, client):
        from core.tests.factories import (
            TournamentFactory,
            TournamentMembershipFactory,
            UserFactory,
        )
        from django.urls import reverse
        tournament = TournamentFactory(is_public=True)
        viewer = UserFactory()
        TournamentMembershipFactory(
            user=viewer, tournament=tournament, role="viewer"
        )
        client.force_login(viewer)
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        response = client.get(url)
        expected_href = reverse(
            "soccer:results_entry", kwargs={"slug": tournament.slug}
        )
        assert expected_href.encode() not in response.content
```

- [ ] **Step 4: Run the new test — expect failure**

Run: `uv run pytest core/tests/test_tournament_views.py::TestDashboardResultsEntryCTA -v`
Expected: FAIL — the CTA link doesn't exist yet.

- [ ] **Step 5: Update the dashboard view context**

In `core/tournament_views.py`, replace the `TournamentDashboardView.get_context_data` body from the `if can_enter_results(...)` block to the end of the method with:

```python
        ctx["can_enter_results"] = can_enter_results(
            self.request.user, self.tournament
        )
        return ctx
```

The `Match` import at the top of the file is now unused by this class. Remove it if no other view in the file uses it; otherwise leave it in place. (Run the file through `uv run ruff check core/tournament_views.py` after Step 7 to confirm.)

- [ ] **Step 6: Update the dashboard template**

In `templates/tournament/dashboard.html`, delete the entire
`{% if results_entry_enabled %}` … `{% endif %}` block (the "Enter a
result" panel with its code-jump form and recent-scheduled list).

Insert, immediately above the `<div class="panel">` that starts the
Properties section, a small CTA block:

```html
{% if can_enter_results %}
  <div class="mb-3">
    <a class="btn btn-primary"
       href="{% url 'soccer:results_entry' slug=tournament.slug %}">
      Enter results →
    </a>
  </div>
{% endif %}
```

- [ ] **Step 7: Run the full dashboard + results-entry test module**

Run: `uv run pytest core/tests/test_tournament_views.py soccer/tests/test_match_results_entry.py -v`
Expected: all tests green.

Run: `uv run ruff check core/tournament_views.py soccer/views.py`
Expected: clean (fix any unused-import warnings by deleting the
import lines).

- [ ] **Step 8: Commit**

```bash
git add core/tournament_views.py templates/tournament/dashboard.html \
        core/tests/test_tournament_views.py
git commit -F - <<'EOF'
refactor(soccer): #28 replace dashboard stopgap with CTA to the grid

Previously the tournament dashboard embedded the #27 stopgap "Enter
a result" panel with an inline code-jump form and a 10-item recent-
scheduled list. This commit removes that panel now that the
dedicated results-entry grid (#28) is live.

- Drop recent_scheduled_matches + results_entry_enabled context; add
  a plain can_enter_results boolean.
- Replace the panel with a single "Enter results →" button that is
  visible to editors/hosts/region admins/superusers only.
- Delete the three tests that exercised the stopgap copy / list /
  jump-to-code on the dashboard; the jump-to-code flow remains
  covered by the existing DashboardJumpToMatchView tests.
- Add two tests asserting CTA visibility for editors and invisibility
  for viewers.
EOF
```

---

## Task 12: Integration smoke — full rapid-entry flow at the server level

**Files:**
- Modify: `soccer/tests/test_match_results_entry.py`

- [ ] **Step 1: Write a server-level rapid-entry integration test**

Append:

```python
class TestRapidEntryIntegration:
    def test_ten_rows_in_sequence(self, client):
        tournament, first = _tournament_with_match()
        league = first.stage.league
        stage = first.stage
        matches = [first] + [
            MatchFactory(
                stage=stage,
                home_team=TeamFactory(league=league),
                away_team=TeamFactory(league=league),
                status=Match.Status.SCHEDULED,
            )
            for _ in range(9)
        ]
        editor = _editor(tournament)
        client.force_login(editor)
        for m in matches:
            url = reverse(
                "soccer:match_result_json",
                kwargs={"slug": tournament.slug, "code": m.code},
            )
            r = _post_json(
                client, url, {"home_goals": 1, "away_goals": 0, "version": m.version}
            )
            assert r.status_code == 200, (m.code, r.status_code, r.content)
            assert r.json()["ok"] is True

        for m in matches:
            m.refresh_from_db()
            assert m.status == Match.Status.COMPLETED
            assert m.home_goals == 1
            assert m.away_goals == 0

    def test_grid_hides_matches_after_completion(self, client):
        tournament, match = _tournament_with_match()
        # Pin scheduled_start to today so default date=today keeps it visible.
        today = _today_in(tournament)
        Match.objects.filter(pk=match.pk).update(
            scheduled_start=_tz.make_aware(
                _dt.datetime.combine(today, _dt.time(10, 0))
            ),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        grid_url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        pre = client.get(grid_url)
        assert match.code.encode() in pre.content

        json_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        _post_json(
            client, json_url,
            {"home_goals": 2, "away_goals": 1, "version": match.version}
        )
        post = client.get(grid_url)
        assert match.code.encode() not in post.content
```

- [ ] **Step 2: Run the tests — expect pass**

Run: `uv run pytest soccer/tests/test_match_results_entry.py::TestRapidEntryIntegration -v`
Expected: 2 passed (the pieces are already in place from earlier tasks).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_match_results_entry.py
git commit -F - <<'EOF'
test(soccer): #28 server-level rapid-entry integration

Ten sequential JSON submits succeed; completed rows disappear from
the grid on the next GET. Locks the loop the JS module drives in
the browser.
EOF
```

---

## Task 13: Final sweep — full suite + lint

**Files:** *(verification only — no commit unless something fails)*

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -x`
Expected: all tests green.

- [ ] **Step 2: Run lint**

Run: `uv run ruff check .`
Expected: clean.

Run: `uv run ruff format --check .`
Expected: clean.

- [ ] **Step 3: Manual QA note for the PR description**

Record this checklist in the PR body (nothing to commit):

- Log in as an editor. Navigate to the tournament dashboard. The "Enter results →" CTA is visible. Viewers / anon do not see it.
- Open the grid. Default filter is today. Changing league / venue / date narrows the row set. "All dates" shows everything. The "Clear filters" link appears when filters are active.
- Type `2` → Tab → `1` → Enter on the first row. Row vanishes. Ghost item appears at the top of the list with the score, an Edit link, and a 60 s countdown. Focus is on the first goals input of the next row.
- Click the ghost Edit link within 60 s. Lands on `/edit/` with the score pre-filled.
- Wait >60 s without clicking. Ghost item disappears.
- Open the same match in two tabs. Submit tab A first; submit tab B. Tab B's row disables with a "Resolve" link pointing at `/edit/`.
- Disable JS. `<noscript>` banner appears at the top of the grid; row Save buttons do nothing. Links still work.

---

## Self-review

**Spec coverage:**
- §2 grid page → Task 2
- §2 JSON endpoint → Tasks 5–9
- §2 JS module → Task 10
- §2 stopgap removal → Task 11
- §3 user flow → Tasks 5–10 (server) + Task 10 (client)
- §3.4 placeholder rows → Task 2 (template branch)
- §4.1 filters → Task 4
- §4.2 JSON endpoint details → Tasks 5–9
- §5 template + JS → Tasks 2, 4, 10, 11
- §6 no service extraction → reflected in Task 5 (view inlines the pipeline)
- §8 tests → all tasks
- §9 concurrency / §10 non-goals → covered implicitly by following the pipeline in Task 5 and by not adding HTMX / bulk endpoints

**Placeholder scan:** none. Each step either shows code, shows a template fragment, or names an exact command.

**Type consistency:** URL name `soccer:results_entry`, template path `templates/soccer/match_results_entry.html`, view class `MatchResultsEntryView`, form CSS class `form.mre-row`, ghost list id `mre-ghost`, status cell class `mre-status`. Used consistently across all tasks.

---

## Execution handoff

Plan complete and saved to
`docs/superpowers/plans/2026-04-22-results-entry-grid.md`. Two
execution options:

1. **Subagent-Driven (recommended)** — I dispatch a fresh subagent per task, review between tasks, fast iteration.
2. **Inline Execution** — execute tasks in this session using `executing-plans`, batch execution with checkpoints.

Which approach?
