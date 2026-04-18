# Tournament CRUD Views Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the four Tournament CRUD views from issue #10 (create/dashboard/edit/delete) with `django-auditlog` wired for `Tournament`, a new `can_create_tournament_in_region` scope helper, and a minimal Bootstrap 5 base template that downstream HTML surfaces inherit.

**Architecture:** Class-based views in a new `core/tournament_views.py` module, protected by the permission mixins from #9. URL layout: create at root (`/tournaments/new/`), dashboard/edit/delete under `/t/<slug>/` via a new `core/tournament_urls.py` that replaces the empty `public.urls` mount. `django-auditlog` captures model changes; tests drive views with `django.test.Client` so the middleware stack (auditlog included) runs.

**Tech Stack:** Django 6.0, django-auditlog 3.x, pytest-django, factory-boy, Bootstrap 5.3 (CDN), `uv` package manager.

**Parent spec:** `docs/superpowers/specs/2026-04-17-tournament-crud-views-design.md`

---

## File Structure

| File | Role |
|---|---|
| `core/scopes.py` | Append `can_create_tournament_in_region` function |
| `core/tests/test_scopes.py` | Append `TestCanCreateTournamentInRegion` class (4 tests) |
| `pyproject.toml` | Add `django-auditlog~=3.0` to `[project].dependencies` |
| `rcj_scoreboard/settings.py` | Append `"auditlog"` to `INSTALLED_APPS`, append middleware |
| `core/models.py` | Append `auditlog.register(Tournament)` at module bottom |
| `templates/base.html` | New — Bootstrap 5 CDN base |
| `templates/tournament/_base_tournament.html` | New — shared left-nav partial |
| `core/forms.py` | New — `TournamentCreateForm`, `TournamentUpdateForm` |
| `core/tournament_views.py` | New — four CBVs (create/dashboard/update/delete) |
| `core/tournament_urls.py` | New — dashboard/edit/delete routes |
| `core/urls.py` | Add `/tournaments/new/` route |
| `rcj_scoreboard/urls.py` | Swap `public.urls` for `core.tournament_urls` at `/t/<slug>/` |
| `public/urls.py` | Update doc comment to reflect vacated state |
| `templates/tournament/dashboard.html` | New — dashboard page |
| `templates/tournament/create.html` | New — create form page |
| `templates/tournament/edit.html` | New — edit form page |
| `templates/tournament/delete.html` | New — delete confirmation page |
| `core/tests/test_tournament_views.py` | New — view integration tests |

**Commit plan:** seven commits, one per task. Each commit leaves the suite green.

---

## Task 1 — Add `can_create_tournament_in_region` scope helper

**Files:**
- Modify: `core/scopes.py`
- Modify: `core/tests/test_scopes.py`

- [x] **Step 1: Write the failing tests**

Append to `core/tests/test_scopes.py`:

```python
# ---------------------------------------------------------------------------
# can_create_tournament_in_region  (site / region admin of that region)
# ---------------------------------------------------------------------------


class TestCanCreateTournamentInRegion:
    def test_site_admin_yes(self):
        admin = UserFactory(is_superuser=True, is_staff=True)
        region = RegionFactory()
        assert scopes.can_create_tournament_in_region(admin, region) is True

    def test_region_admin_of_that_region_yes(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        assert scopes.can_create_tournament_in_region(user, region) is True

    def test_region_admin_of_other_region_no(self):
        user = UserFactory()
        region = RegionFactory()
        other = RegionFactory()
        RegionAdminFactory(user=user, region=other)
        assert scopes.can_create_tournament_in_region(user, region) is False

    def test_anon_no(self):
        region = RegionFactory()
        assert scopes.can_create_tournament_in_region(AnonymousUser(), region) is False

    def test_inactive_user_no(self):
        region = RegionFactory()
        user = UserFactory(is_active=False)
        RegionAdminFactory(user=user, region=region)
        assert scopes.can_create_tournament_in_region(user, region) is False

    def test_unknown_caller_raises_not_implemented(self):
        region = RegionFactory()

        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_create_tournament_in_region(FakeToken(), region)
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_scopes.py::TestCanCreateTournamentInRegion -v`
Expected: `AttributeError: module 'core.scopes' has no attribute 'can_create_tournament_in_region'`.

- [x] **Step 3: Append the implementation**

Append to `core/scopes.py` (after `can_manage_members`):

```python
def can_create_tournament_in_region(user_or_token, region) -> bool:
    """True if the caller may create a tournament in ``region``.

    Site admins may create anywhere. Region admins may create only in
    regions they administer. Editors / hosts / anonymous get no rights
    from this predicate — creation is a region-admin concern, orthogonal
    to any tournament-scoped role.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    return RegionAdmin.objects.filter(user=user, region=region).exists()
```

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_scopes.py -v`
Expected: all existing tests + 6 new tests pass (41 + 6 = 47, plus 1 skip on SQLite = 47 passed, 1 skipped).

- [x] **Step 5: Commit**

```bash
git add core/scopes.py core/tests/test_scopes.py
git commit -F - <<'EOF'
feat(core): add can_create_tournament_in_region scope predicate (#10)

Previously the scopes module exposed only "can edit / view / enter
results on a tournament that already exists." #10's create view needs
the prior step: "can this caller create a tournament in this region?".
The cross-agent review of #9 flagged this exact gap so views wouldn't
re-derive the answer from RegionAdmin directly.

- Add can_create_tournament_in_region returning True for site admins
  (anywhere) and region admins (in their own regions); False for
  editors / hosts / anonymous / inactive; NotImplementedError on
  unknown caller types so the #32 stub behavior stays uniform
- Cover all six role branches in TestCanCreateTournamentInRegion,
  mirroring the shape of the surrounding predicate test classes
EOF
```

---

## Task 2 — Install `django-auditlog` and register `Tournament`

**Files:**
- Modify: `pyproject.toml`
- Modify: `rcj_scoreboard/settings.py`
- Modify: `core/models.py`
- Create: `core/tests/test_auditlog_registration.py`

- [x] **Step 1: Add the dependency**

Edit `pyproject.toml`. In the `[project].dependencies` list, add this line alphabetically (between `django-sesame` and `psycopg`, because `auditlog` comes before `countries` in the existing order of `django-auditlog` vs `django-countries` — actually `auditlog` < `countries` alphabetically, so it comes right after `django`):

Current block (read around lines 6–13):

```toml
dependencies = [
    "django~=6.0",
    "psycopg[binary]~=3.2",
    "django-environ",
    "django-countries~=8.2",
    "whitenoise",
    "django-sesame>=3.2.3",
    "django-ratelimit>=4.1.0",
]
```

Change to:

```toml
dependencies = [
    "django~=6.0",
    "psycopg[binary]~=3.2",
    "django-auditlog~=3.0",
    "django-environ",
    "django-countries~=8.2",
    "whitenoise",
    "django-sesame>=3.2.3",
    "django-ratelimit>=4.1.0",
]
```

Then sync the lock file:

Run: `uv lock`
Expected: `uv.lock` is updated with `django-auditlog` entries, no errors.

- [x] **Step 2: Install the package**

Run: `uv sync`
Expected: `django-auditlog` (and its dependency `python-dateutil`, already transitively installed) appears in the environment.

- [x] **Step 3: Enable in settings**

Edit `rcj_scoreboard/settings.py`. In `INSTALLED_APPS`, append `"auditlog"` at the end:

```python
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_countries",
    "auditlog",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
    "public.apps.PublicConfig",
]
```

In `MIDDLEWARE`, append the auditlog middleware AFTER `AuthenticationMiddleware` (so `request.user` is populated when auditlog's signals fire):

```python
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # AuditlogMiddleware MUST run after AuthenticationMiddleware so
    # request.user is populated when auditlog's pre_save / post_delete
    # signals fire; otherwise change entries have actor=None.
    "auditlog.middleware.AuditlogMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
```

- [x] **Step 4: Register the Tournament model**

Edit `core/models.py`. At the very end of the file (after the last class), append:

```python


# Audit-log registration (#10). Kept at module bottom so the import fires
# after Tournament is fully defined. #38 will extend this to other models.
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Tournament)
```

The `# noqa: E402` silences ruff's "module level import not at top" — intentional because `auditlog.register` consumes the concrete class.

- [x] **Step 5: Apply migrations**

Run: `uv run python manage.py migrate`
Expected: `auditlog` migrations apply successfully; no errors. The dev SQLite database now has an `auditlog_logentry` table.

- [x] **Step 6: Write a smoke test proving the registration works**

Create `core/tests/test_auditlog_registration.py`:

```python
"""Verify django-auditlog is wired for Tournament (issue #10)."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db


def test_creating_a_tournament_produces_an_audit_entry():
    t = TournamentFactory()
    entries = LogEntry.objects.get_for_object(t)
    assert entries.count() == 1
    assert entries.first().action == LogEntry.Action.CREATE


def test_deleting_a_tournament_produces_an_audit_entry():
    t = TournamentFactory()
    pk = t.pk
    t.delete()
    # DELETE entry stays even after the tournament row is gone, keyed
    # by content_type + object_pk.
    entries = LogEntry.objects.filter(object_pk=str(pk))
    assert any(e.action == LogEntry.Action.DELETE for e in entries)


def test_updating_a_tournament_field_produces_an_audit_entry():
    t = TournamentFactory(name="Original")
    t.name = "Renamed"
    t.save()
    entries = LogEntry.objects.get_for_object(t)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) == 1
    assert "name" in update_entries[0].changes_dict
```

- [x] **Step 7: Run the new tests**

Run: `uv run pytest core/tests/test_auditlog_registration.py -v`
Expected: 3 passed.

- [x] **Step 8: Run the full core test suite to confirm no regressions**

Run: `uv run pytest core/tests/ -q`
Expected: all pre-existing tests still pass (47 scopes + 35 mixins + others + 3 new auditlog = ~260+ passing, 1 skipped).

- [x] **Step 9: Commit**

```bash
git add pyproject.toml uv.lock rcj_scoreboard/settings.py core/models.py core/tests/test_auditlog_registration.py
git commit -F - <<'EOF'
feat(core): install django-auditlog and register Tournament (#10)

Issue #10's "delete requires audit-logged" acceptance needs an audit
trail we don't have yet. django-auditlog is the package the parent
spec §15.2 names, so install it now, register Tournament only, and
let #38 extend registration to Match / Stage / Team / Referee / etc.
The host-visible audit log UI (§15.2) is #40's territory.

- Add django-auditlog~=3.0 to pyproject dependencies + lock file
- Append "auditlog" to INSTALLED_APPS and AuditlogMiddleware to
  MIDDLEWARE; ordering matters (must be after AuthenticationMiddleware
  so request.user populates actor on signal fire)
- Register Tournament via auditlog.register at core/models.py bottom;
  the E402 suppression is intentional so the register call happens
  after the class is defined
- Add core/tests/test_auditlog_registration.py covering create /
  update / delete entries; these tests double as the "is auditlog
  wired?" canary if a future settings change breaks the pipeline
EOF
```

---

## Task 3 — Add base templates (Bootstrap 5 + tournament partial)

**Files:**
- Create: `templates/base.html`
- Create: `templates/tournament/_base_tournament.html`

- [ ] **Step 1: Create the Bootstrap 5 base template**

**SRI-hash note:** the `integrity="sha384-..."` values below match Bootstrap's canonical 5.3.3 release. Before committing, verify them against https://www.jsdelivr.com/package/npm/bootstrap?version=5.3.3 (click "Copy SRI Hash"). If they diverge — e.g. jsdelivr has republished with a new hash — use the site's values instead and note the discrepancy in the commit message.

Create `templates/base.html`:

```html
{% load static %}
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{% block title %}RCJ Scoreboard{% endblock %}</title>

    {# Bootstrap 5.3 via CDN. SRI hashes come from the official release #}
    {# notes at https://github.com/twbs/bootstrap/releases — bump both  #}
    {# CSS and JS hashes together whenever the version changes.         #}
    <link rel="stylesheet"
          href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css"
          integrity="sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH"
          crossorigin="anonymous">
  </head>
  <body>
    <nav class="navbar navbar-dark bg-dark">
      <div class="container-fluid">
        <a class="navbar-brand" href="/">RCJ Scoreboard</a>
        <div class="d-flex">
          {% if request.user.is_authenticated %}
            <span class="navbar-text me-3">{{ request.user.email }}</span>
            <a class="btn btn-outline-light btn-sm"
               href="{% url 'accounts:logout' %}">Log out</a>
          {% else %}
            <a class="btn btn-outline-light btn-sm"
               href="{% url 'accounts:login' %}">Log in</a>
          {% endif %}
        </div>
      </div>
    </nav>

    <main class="container-fluid py-3">
      {% block content %}{% endblock %}
    </main>

    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"
            integrity="sha384-YvpcrYf0tY3lHB60NNkmXc5s9fDVZLESaAA55NDzOxhy9GkcIdslK1eN7N6jIeHz"
            crossorigin="anonymous"></script>
  </body>
</html>
```

- [ ] **Step 2: Create the tournament-scope partial**

Create `templates/tournament/_base_tournament.html`:

```html
{% extends "base.html" %}

{% block title %}{{ tournament.name }} · RCJ Scoreboard{% endblock %}

{% block content %}
<div class="row">
  <aside class="col-12 col-md-3 col-lg-2 mb-3">
    <div class="list-group">
      <h6 class="list-group-item list-group-item-secondary mb-0">
        {{ tournament.name }}
      </h6>
      {% for label, url_name, enabled in nav_items %}
        {% if enabled %}
          <a href="{% url url_name slug=tournament.slug %}"
             class="list-group-item list-group-item-action">{{ label }}</a>
        {% else %}
          <span class="list-group-item text-muted"
                aria-disabled="true"
                title="Not available yet">{{ label }}</span>
        {% endif %}
      {% endfor %}
    </div>
  </aside>

  <section class="col-12 col-md-9 col-lg-10">
    <div class="d-flex justify-content-between align-items-start mb-3">
      <h1 class="h3 mb-0">{% block tournament_heading %}{{ tournament.name }}{% endblock %}</h1>
      <div>{% block tournament_actions %}{% endblock %}</div>
    </div>

    {% block tournament_content %}{% endblock %}
  </section>
</div>
{% endblock %}
```

- [ ] **Step 3: Verify templates are syntactically valid**

Run: `uv run python manage.py shell -c "from django.template.loader import get_template; get_template('base.html'); get_template('tournament/_base_tournament.html'); print('ok')"`
Expected: `ok` prints. Any template syntax error surfaces here.

- [ ] **Step 4: Run the test suite (sanity check — nothing depends on these yet)**

Run: `uv run pytest core/tests/ -q`
Expected: no regressions.

- [ ] **Step 5: Commit**

```bash
git add templates/base.html templates/tournament/_base_tournament.html
git commit -F - <<'EOF'
feat(templates): add Bootstrap 5 base + tournament partial (#10)

Previously only the /accounts/ templates existed; the first
tournament-facing view (#10 dashboard) needs a shared frame. Rather
than inline the chrome in the dashboard template, introduce base.html
as the project-wide shell and _base_tournament.html as the tournament-
scope inner frame. Downstream issues (#11 League CRUD, #30 public
views, #27 result entry) extend these two files, not the dashboard.

- base.html: Bootstrap 5.3 via CDN with pinned SRI hashes and a
  comment pointing maintainers at the official release notes for
  future version bumps; a minimal top navbar with login/logout
  affordance; {% block title %} and {% block content %} for children
- _base_tournament.html: extends base.html, exposes a Bootstrap
  list-group left nav driven by a nav_items context variable so views
  can enable / disable items per their downstream-issue availability;
  three blocks (tournament_heading / tournament_actions /
  tournament_content) keep the dashboard / edit / delete pages lean
- No django-htmx / Alpine yet — first needed by #27 match result form
EOF
```

---

## Task 4 — Dashboard view + URL wiring

**Files:**
- Create: `core/tournament_urls.py`
- Create: `core/tournament_views.py`
- Create: `templates/tournament/dashboard.html`
- Modify: `rcj_scoreboard/urls.py`
- Modify: `public/urls.py`
- Create: `core/tests/test_tournament_views.py`

- [ ] **Step 1: Write the failing tests for the dashboard view**

Create `core/tests/test_tournament_views.py`:

```python
"""Integration tests for the tournament CRUD views (#10)."""

import pytest
from django.test import Client

from core.tests.factories import (
    RegionAdminFactory,
    RegionFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TournamentDashboardView  (/t/<slug>/)
# ---------------------------------------------------------------------------


class TestTournamentDashboardView:
    def test_public_anon_sees_dashboard(self):
        t = TournamentFactory(is_public=True, name="Open Cup")
        response = Client().get(f"/t/{t.slug}/")
        assert response.status_code == 200
        assert b"Open Cup" in response.content

    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/")
        assert response.status_code == 404

    def test_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 404

    def test_private_host_sees_dashboard_with_admin_actions(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 200
        # Host sees edit / delete action buttons.
        assert b"Edit" in response.content
        assert b"Delete" in response.content

    def test_public_authenticated_non_member_sees_dashboard_without_admin_actions(self):
        t = TournamentFactory(is_public=True)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 200
        # Non-host authenticated user gets dashboard without admin buttons.
        # Match on the href to be specific (the word "Edit" could appear
        # elsewhere later); the edit URL contains "/edit/".
        assert f"/t/{t.slug}/edit/".encode() not in response.content
        assert f"/t/{t.slug}/delete/".encode() not in response.content

    def test_nonexistent_slug_gets_404(self):
        response = Client().get("/t/does-not-exist/")
        assert response.status_code == 404
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest core/tests/test_tournament_views.py -v`
Expected: tests fail (404 for everything, because no view is wired yet).

- [ ] **Step 3: Create `core/tournament_views.py` with the dashboard view**

Create `core/tournament_views.py`:

```python
"""HTML class-based views for tournament CRUD (issue #10).

Only the dashboard lives here after Task 4. Create / update / delete
arrive in Tasks 5–7.
"""

from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.scopes import can_edit_tournament


def _nav_items(tournament):
    """Left-nav entries for the tournament frame.

    Each tuple is (label, url_name or None, enabled: bool). Items whose
    downstream views do not yet exist render as disabled placeholders.
    Downstream issues (#11 / #12 / #13 / #27 / #28 / #30) flip `enabled`
    to True and point url_name at their concrete route.
    """
    return [
        ("Dashboard", "tournament:dashboard", True),
        ("Venues", None, False),     # #13
        ("Leagues", None, False),    # #11
        ("Stages", None, False),     # #11
        ("Teams", None, False),      # #12
        ("Referees", None, False),   # #17
        ("Schedule", None, False),   # #26
        ("Matches", None, False),    # #27 / #28
        ("Standings", None, False),  # #30
        ("Publish", None, False),    # #30 (is_public toggle)
    ]


class TournamentDashboardView(PublicOrMemberMixin, TemplateView):
    """Tournament landing page at /t/<slug>/.

    Visible per PublicOrMemberMixin semantics (#9): private tournaments
    404 for non-members. Host-only action buttons are conditionally
    rendered in the template via ``can_edit``.
    """

    template_name = "tournament/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["leagues"] = self.tournament.leagues.order_by("order", "name")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
```

- [ ] **Step 4: Create `core/tournament_urls.py`**

Create `core/tournament_urls.py`:

```python
"""URL routes mounted at /t/<slug>/ for tournament-scope views (#10).

Replaces the vacated public.urls mount; #30 will re-introduce public
pages (standings / schedule / matches) under a fresh mounting strategy.
"""

from django.urls import path

from core import tournament_views

app_name = "tournament"

urlpatterns = [
    path(
        "",
        tournament_views.TournamentDashboardView.as_view(),
        name="dashboard",
    ),
]
```

- [ ] **Step 5: Create the dashboard template**

Uses hard-coded paths for the Edit / Delete buttons rather than `{% url 'tournament:edit' %}` / `{% url 'tournament:delete' %}`. Those URL names don't exist until Tasks 6 and 7 land, and any render-as-host path would hit `NoReverseMatch`. Task 7 flips both links to `{% url %}` once both reverse targets exist.

Create `templates/tournament/dashboard.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_actions %}
  {% if can_edit %}
    {# Hard-coded paths until Task 7 wires tournament:edit / :delete. #}
    <a class="btn btn-outline-primary btn-sm me-2"
       href="/t/{{ tournament.slug }}/edit/">Edit</a>
    <a class="btn btn-outline-danger btn-sm"
       href="/t/{{ tournament.slug }}/delete/">Delete</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<dl class="row">
  <dt class="col-sm-3">Region</dt>
  <dd class="col-sm-9">{{ tournament.region.name }}</dd>

  <dt class="col-sm-3">Dates</dt>
  <dd class="col-sm-9">{{ tournament.start_date }} — {{ tournament.end_date }} ({{ tournament.timezone }})</dd>

  <dt class="col-sm-3">Visibility</dt>
  <dd class="col-sm-9">
    {% if tournament.is_public %}
      <span class="badge bg-success">Public</span>
    {% else %}
      <span class="badge bg-secondary">Private</span>
    {% endif %}
  </dd>

  {% if tournament.description %}
    <dt class="col-sm-3">Description</dt>
    <dd class="col-sm-9">{{ tournament.description|linebreaksbr }}</dd>
  {% endif %}
</dl>

<h2 class="h5 mt-4">Leagues</h2>
{% if leagues %}
  <ul class="list-unstyled">
    {% for league in leagues %}
      <li><strong>{{ league.abbrev }}</strong> — {{ league.name }}</li>
    {% endfor %}
  </ul>
{% else %}
  <p class="text-muted">No leagues yet.</p>
{% endif %}
{% endblock %}
```

- [ ] **Step 6: Swap `public.urls` for `core.tournament_urls` in the root URLconf**

Edit `rcj_scoreboard/urls.py`. Change:

```python
    path("t/<slug:slug>/", include("public.urls")),
```

to:

```python
    path("t/<slug:slug>/", include("core.tournament_urls")),
```

- [ ] **Step 7: Update `public/urls.py`'s docstring to reflect the vacated state**

Edit `public/urls.py`. Change:

```python
"""Public tournament URLs mounted under /t/<slug>/. Populated by issue #30."""

app_name = "public"

urlpatterns: list = []
```

to:

```python
"""Public tournament URLs.

Vacated by #10, which moved /t/<slug>/ routing to core.tournament_urls.
Issue #30 will re-introduce public read pages (standings / schedule /
matches) under a fresh mounting strategy; the app remains registered
(see INSTALLED_APPS) so its migration chain and app label are ready.
"""

app_name = "public"

urlpatterns: list = []
```

- [ ] **Step 8: Run the dashboard tests**

Run: `uv run pytest core/tests/test_tournament_views.py -v`
Expected: all 6 `TestTournamentDashboardView` tests pass.

- [ ] **Step 9: Run the full core suite**

Run: `uv run pytest core/tests/ -q`
Expected: no regressions; full suite green.

- [ ] **Step 10: Commit**

```bash
git add core/tournament_urls.py core/tournament_views.py templates/tournament/dashboard.html rcj_scoreboard/urls.py public/urls.py core/tests/test_tournament_views.py
git commit -F - <<'EOF'
feat(core): add TournamentDashboardView at /t/<slug>/ (#10)

Previously /t/<slug>/ routed to public.urls (empty stub); this commit
swaps it for core.tournament_urls and ships the dashboard landing page.
PublicOrMemberMixin handles the 404-vs-render decision so private
slugs remain indistinguishable from nonexistent ones (the leak-free
property from #9).

- Add core/tournament_views.py with TournamentDashboardView +
  _nav_items helper that describes the left-nav (§6 of parent spec)
  and marks each item enabled/disabled based on whether its
  downstream view exists yet
- Add core/tournament_urls.py (app_name="tournament") with the
  dashboard route; root URLconf now mounts it at /t/<slug>/
- Add templates/tournament/dashboard.html extending the new
  tournament partial; Edit / Delete buttons are gated on `can_edit`
  and use hard-coded paths for now (Task 7 flips to {% url %}
  once the reverse targets exist)
- Update public/urls.py docstring to reflect the vacated state;
  #30 will re-introduce public pages under a fresh mounting
- Six Client-driven tests covering public-anon / private-anon /
  private-non-member / private-host / public-authenticated-non-host /
  nonexistent-slug; the private-host case asserts admin buttons render
EOF
```

---

## Task 5 — Create view + form + template

**Files:**
- Create: `core/forms.py`
- Modify: `core/tournament_views.py`
- Modify: `core/urls.py`
- Create: `templates/tournament/create.html`
- Modify: `core/tests/test_tournament_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_tournament_views.py`:

```python
from core.models import Tournament, TournamentMembership


# ---------------------------------------------------------------------------
# TournamentCreateView  (/tournaments/new/)
# ---------------------------------------------------------------------------


class TestTournamentCreateView:
    def _post_payload(self, region, **overrides):
        payload = {
            "name": "My Tournament",
            "slug": "my-tournament",
            "region": region.pk,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
            "description": "",
        }
        payload.update(overrides)
        return payload

    def test_anonymous_is_redirected_to_login(self):
        response = Client().get("/tournaments/new/")
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_authenticated_non_region_admin_gets_403(self):
        client = Client()
        client.force_login(UserFactory())
        response = client.get("/tournaments/new/")
        assert response.status_code == 403

    def test_region_admin_can_load_the_form(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)
        response = client.get("/tournaments/new/")
        assert response.status_code == 200

    def test_region_admin_creates_tournament_and_becomes_host(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(region))
        assert response.status_code == 302
        assert response["Location"] == "/t/my-tournament/"

        t = Tournament.objects.get(slug="my-tournament")
        assert t.region == region
        assert TournamentMembership.objects.filter(
            user=user, tournament=t, role="host"
        ).exists()

    def test_region_admin_cannot_create_in_foreign_region(self):
        user = UserFactory()
        own = RegionFactory()
        foreign = RegionFactory()
        RegionAdminFactory(user=user, region=own)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(foreign))
        # Form re-renders with a region-choice validation error; no row
        # was created.
        assert response.status_code == 200
        assert Tournament.objects.filter(slug="my-tournament").count() == 0

    def test_site_admin_creates_without_host_membership_row(self):
        admin = UserFactory(is_superuser=True, is_staff=True)
        region = RegionFactory()
        client = Client()
        client.force_login(admin)

        response = client.post("/tournaments/new/", self._post_payload(region))
        assert response.status_code == 302

        t = Tournament.objects.get(slug="my-tournament")
        # Site admins already have can_edit via is_superuser; avoid
        # adding noise to the audit trail with a redundant membership.
        assert not TournamentMembership.objects.filter(user=admin, tournament=t).exists()

    def test_invalid_slug_re_renders_form(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        payload = self._post_payload(region, slug="Invalid Slug!")
        response = client.post("/tournaments/new/", payload)
        assert response.status_code == 200
        assert Tournament.objects.filter(name="My Tournament").count() == 0

    def test_duplicate_slug_re_renders_form(self):
        existing = TournamentFactory(slug="my-tournament")
        user = UserFactory()
        RegionAdminFactory(user=user, region=existing.region)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(existing.region))
        assert response.status_code == 200
        assert Tournament.objects.filter(slug="my-tournament").count() == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentCreateView -v`
Expected: every test fails (404 — the URL is not wired).

- [ ] **Step 3: Create `core/forms.py`**

Create `core/forms.py`:

```python
"""Forms for core HTML views (issue #10)."""

import zoneinfo

from django import forms

from core.models import Region, RegionAdmin, Tournament
from core.scopes import can_create_tournament_in_region

# Timezone choices computed once at module import; same set for the
# lifetime of the process (several hundred entries, ~10KB).
_TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())


class TournamentCreateForm(forms.ModelForm):
    """Create-time form. `user` kwarg scopes the region picker.

    On submit, clean_region re-verifies the region against the scope
    helper so a tampered <select> value cannot slip past.
    """

    class Meta:
        model = Tournament
        fields = ["name", "slug", "region", "start_date", "end_date", "timezone", "description"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = forms.ChoiceField(choices=_TIMEZONE_CHOICES)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        if user is None or not user.is_authenticated:
            # No useful region choices for anonymous callers; the view
            # should reject these before this branch is reached.
            self.fields["region"].queryset = Region.objects.none()
        elif user.is_superuser:
            self.fields["region"].queryset = Region.objects.all().order_by("name")
        else:
            self.fields["region"].queryset = (
                Region.objects.filter(admins__user=user).order_by("name").distinct()
            )

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError(
                "You are not a region admin of the selected region."
            )
        return region


class TournamentUpdateForm(forms.ModelForm):
    """Edit form. `region` is not editable — transfers are site-admin only."""

    class Meta:
        model = Tournament
        fields = [
            "name",
            "slug",
            "start_date",
            "end_date",
            "timezone",
            "points_win",
            "points_draw",
            "points_loss",
            "has_third_place_match",
            "is_public",
            "description",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = forms.ChoiceField(choices=_TIMEZONE_CHOICES)
```

- [ ] **Step 4: Add `TournamentCreateView` to `core/tournament_views.py`**

Append to `core/tournament_views.py`:

```python
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic.edit import FormView

from core.forms import TournamentCreateForm
from core.models import Region, RegionAdmin, TournamentMembership


class TournamentCreateView(LoginRequiredMixin, FormView):
    """Create a new tournament; caller becomes host (non-superusers).

    Site admins pass through without needing a RegionAdmin row, and
    intentionally do NOT get a host membership — their `is_superuser`
    already grants every tournament-scope right; a redundant row would
    only add noise to the audit trail.
    """

    template_name = "tournament/create.html"
    form_class = TournamentCreateForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_superuser:
            # Must be a region admin somewhere to see the form at all.
            if not RegionAdmin.objects.filter(user=request.user).exists():
                raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        tournament = form.save()
        if not self.request.user.is_superuser:
            TournamentMembership.objects.create(
                user=self.request.user,
                tournament=tournament,
                role=TournamentMembership.Role.HOST,
            )
        return redirect("tournament:dashboard", slug=tournament.slug)
```

- [ ] **Step 5: Wire the route in `core/urls.py`**

Current content of `core/urls.py`:

```python
"""Root-mounted URLs for the core app. Populated by issue #10."""

app_name = "core"

urlpatterns: list = []
```

Replace with:

```python
"""Root-mounted URLs for the core app."""

from django.urls import path

from core import tournament_views

app_name = "core"

urlpatterns = [
    path(
        "tournaments/new/",
        tournament_views.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
]
```

- [ ] **Step 6: Create the create-page template**

Create `templates/tournament/create.html`:

```html
{% extends "base.html" %}

{% block title %}Create tournament · RCJ Scoreboard{% endblock %}

{% block content %}
<div class="row">
  <div class="col-lg-8 col-xl-6">
    <h1 class="h3 mb-3">Create tournament</h1>

    <form method="post" novalidate>
      {% csrf_token %}

      {% for field in form %}
        <div class="mb-3">
          <label for="{{ field.id_for_label }}" class="form-label">{{ field.label }}</label>
          {{ field }}
          {% if field.help_text %}
            <div class="form-text">{{ field.help_text }}</div>
          {% endif %}
          {% if field.errors %}
            <div class="invalid-feedback d-block">
              {% for err in field.errors %}{{ err }}{% endfor %}
            </div>
          {% endif %}
        </div>
      {% endfor %}

      {% if form.non_field_errors %}
        <div class="alert alert-danger">{{ form.non_field_errors }}</div>
      {% endif %}

      <button type="submit" class="btn btn-primary">Create tournament</button>
      <a href="/" class="btn btn-link">Cancel</a>
    </form>
  </div>
</div>
{% endblock %}
```

The `{{ field }}` rendering uses Django's default widget HTML which is not Bootstrap-styled. Polish (adding `class="form-control"`) is straightforward but optional for v1. The `novalidate` on the form lets server-side validation messages always surface (browser-level date validation would otherwise hide our form errors).

- [ ] **Step 7: Run the create-view tests**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentCreateView -v`
Expected: all 8 tests pass.

- [ ] **Step 8: Run the full core suite**

Run: `uv run pytest core/tests/ -q`
Expected: no regressions.

- [ ] **Step 9: Commit**

```bash
git add core/forms.py core/tournament_views.py core/urls.py templates/tournament/create.html core/tests/test_tournament_views.py
git commit -F - <<'EOF'
feat(core): add TournamentCreateView at /tournaments/new/ (#10)

Previously there was no way to create a tournament outside the Django
admin; this commit lands the host-onboarding entry point. Region
admins see only their own regions in the picker, site admins see all,
and the create action auto-promotes the caller to host (for non-
superusers) inside a single transaction so a partial failure cannot
leave a tournament without an owner.

- Add core/forms.py with TournamentCreateForm (region queryset
  scoped by caller; clean_region re-verifies against the scope
  helper so a tampered select cannot escape) and the
  TournamentUpdateForm scaffold used by Task 6
- Add TournamentCreateView to core/tournament_views.py; dispatch
  rejects non-admin users with 403; form_valid creates the
  tournament + host membership inside transaction.atomic
- Wire /tournaments/new/ in core/urls.py and add the Bootstrap
  create form template with Django's default field rendering
- Eight Client-driven tests covering anon / non-admin / region
  admin happy-path / foreign-region submit / site-admin path /
  invalid slug / duplicate slug; the happy-path test asserts
  the redirect target AND the auto-created host membership
EOF
```

---

## Task 6 — Update view + form + template

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/tournament/edit.html`
- Modify: `core/tests/test_tournament_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_tournament_views.py`:

```python
# ---------------------------------------------------------------------------
# TournamentUpdateView  (/t/<slug>/edit/)
# ---------------------------------------------------------------------------


class TestTournamentUpdateView:
    def _payload(self, tournament, **overrides):
        payload = {
            "name": tournament.name,
            "slug": tournament.slug,
            "start_date": tournament.start_date.isoformat(),
            "end_date": tournament.end_date.isoformat(),
            "timezone": tournament.timezone,
            "points_win": tournament.points_win,
            "points_draw": tournament.points_draw,
            "points_loss": tournament.points_loss,
            "has_third_place_match": tournament.has_third_place_match,
            "is_public": tournament.is_public,
            "description": tournament.description,
        }
        payload.update(overrides)
        return payload

    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/edit/")
        assert response.status_code == 404

    def test_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 404

    def test_editor_gets_403(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 403

    def test_host_can_load_the_form(self):
        t = TournamentFactory(is_public=False, name="Pre-rename")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 200
        assert b"Pre-rename" in response.content

    def test_host_can_save_changes(self):
        t = TournamentFactory(is_public=False, name="Pre-rename")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/t/{t.slug}/edit/",
            self._payload(t, name="Post-rename", is_public=True),
        )
        assert response.status_code == 302
        assert response["Location"] == f"/t/{t.slug}/"
        t.refresh_from_db()
        assert t.name == "Post-rename"
        assert t.is_public is True

    def test_invalid_dates_re_render_form(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        # end_date before start_date is rejected by Tournament.clean().
        response = client.post(
            f"/t/{t.slug}/edit/",
            self._payload(
                t,
                start_date="2026-06-03",
                end_date="2026-06-01",
            ),
        )
        assert response.status_code == 200
        t.refresh_from_db()
        # start_date didn't change.
        assert t.start_date.isoformat() != "2026-06-03"
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentUpdateView -v`
Expected: tests fail (404 for everything — route not wired).

- [ ] **Step 3: Add `TournamentUpdateView` to `core/tournament_views.py`**

Append to `core/tournament_views.py`:

```python
from django.urls import reverse
from django.views.generic.edit import UpdateView

from core.forms import TournamentUpdateForm
from core.mixins import HostRequiredMixin
from core.models import Tournament


class TournamentUpdateView(HostRequiredMixin, UpdateView):
    """Edit tournament config. Host-only (site/region admins pass via HostRequiredMixin).

    The region FK is not editable — cross-region transfers are a
    site-admin operation via Django admin (v1 scope cut).
    """

    model = Tournament
    form_class = TournamentUpdateForm
    template_name = "tournament/edit.html"
    slug_field = "slug"
    slug_url_kwarg = "slug"

    def get_success_url(self):
        return reverse("tournament:dashboard", kwargs={"slug": self.object.slug})
```

`HostRequiredMixin` expects `self.tournament` to be resolvable via `_TournamentScopedMixin.get_tournament()`, which resolves from `self.kwargs['slug']`. `UpdateView` ALSO resolves by slug via `get_object`. Both point at the same model, so they agree. The mixin's `self.tournament` is the one used by the permission check; `UpdateView.get_object()` runs separately to populate the form. Django calls `get_object` inside `get()` / `post()`, after `dispatch()`, so the permission check has already fired by then.

- [ ] **Step 4: Add the edit route**

Modify `core/tournament_urls.py`:

```python
"""URL routes mounted at /t/<slug>/ for tournament-scope views (#10)."""

from django.urls import path

from core import tournament_views

app_name = "tournament"

urlpatterns = [
    path(
        "",
        tournament_views.TournamentDashboardView.as_view(),
        name="dashboard",
    ),
    path(
        "edit/",
        tournament_views.TournamentUpdateView.as_view(),
        name="edit",
    ),
]
```

- [ ] **Step 5: Create the edit template**

Create `templates/tournament/edit.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_heading %}Edit tournament{% endblock %}

{% block tournament_content %}
<form method="post" novalidate>
  {% csrf_token %}

  {% for field in form %}
    <div class="mb-3">
      <label for="{{ field.id_for_label }}" class="form-label">{{ field.label }}</label>
      {{ field }}
      {% if field.help_text %}
        <div class="form-text">{{ field.help_text }}</div>
      {% endif %}
      {% if field.errors %}
        <div class="invalid-feedback d-block">
          {% for err in field.errors %}{{ err }}{% endfor %}
        </div>
      {% endif %}
    </div>
  {% endfor %}

  {% if form.non_field_errors %}
    <div class="alert alert-danger">{{ form.non_field_errors }}</div>
  {% endif %}

  <button type="submit" class="btn btn-primary">Save changes</button>
  <a href="/t/{{ tournament.slug }}/" class="btn btn-link">Cancel</a>
</form>
{% endblock %}
```

- [ ] **Step 6: Run the update-view tests**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentUpdateView -v`
Expected: all 6 tests pass.

- [ ] **Step 7: Run the full core suite**

Run: `uv run pytest core/tests/ -q`
Expected: no regressions.

- [ ] **Step 8: Commit**

```bash
git add core/tournament_views.py core/tournament_urls.py templates/tournament/edit.html core/tests/test_tournament_views.py
git commit -F - <<'EOF'
feat(core): add TournamentUpdateView at /t/<slug>/edit/ (#10)

Previously hosts had no way to edit tournament config without Django
admin access. This commit ships the edit form on top of the #9
HostRequiredMixin, so region FK transfers stay site-admin-only while
everything a host would normally change (name, dates, timezone,
points scheme, is_public, description, has_third_place_match) is
self-service.

- Add TournamentUpdateView with HostRequiredMixin + ModelForm
  (TournamentUpdateForm, already scaffolded in Task 5's core/forms.py)
- Wire /t/<slug>/edit/ in core/tournament_urls.py under
  app_name="tournament" so {% url "tournament:edit" slug=... %}
  reverses cleanly
- Add templates/tournament/edit.html extending the tournament
  partial; the model's existing clean() catches end_date < start_date
  and surfaces as a form error
- Six Client-driven tests covering private-anon / private-non-member
  / editor / host load / host save + redirect + field update /
  invalid-dates reject
EOF
```

---

## Task 7 — Delete view + template + switch dashboard to reverse URLs

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/tournament/delete.html`
- Modify: `templates/tournament/dashboard.html`
- Modify: `core/tests/test_tournament_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_tournament_views.py`:

```python
from auditlog.models import LogEntry


# ---------------------------------------------------------------------------
# TournamentDeleteView  (/t/<slug>/delete/)
# ---------------------------------------------------------------------------


class TestTournamentDeleteView:
    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/delete/")
        assert response.status_code == 404

    def test_editor_gets_403(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/delete/")
        assert response.status_code == 403

    def test_host_sees_confirmation_page_on_get(self):
        t = TournamentFactory(is_public=False, name="Doomed")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/delete/")
        assert response.status_code == 200
        assert b"Doomed" in response.content

    def test_host_can_delete_on_post(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(f"/t/{t.slug}/delete/")
        assert response.status_code == 302
        assert response["Location"] == "/"
        assert Tournament.objects.filter(pk=t.pk).count() == 0

    def test_delete_is_audit_logged(self):
        t = TournamentFactory(is_public=False)
        pk = t.pk
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        client.post(f"/t/{t.slug}/delete/")

        delete_entries = LogEntry.objects.filter(
            object_pk=str(pk),
            action=LogEntry.Action.DELETE,
        )
        assert delete_entries.count() == 1
        assert delete_entries.first().actor == user

    def test_host_post_to_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        response = client.post(f"/t/{t.slug}/delete/")
        assert response.status_code == 404
        assert Tournament.objects.filter(pk=t.pk).exists()

    def test_dashboard_host_buttons_use_reverse_urls(self):
        """After Task 7 the dashboard template switches from hard-coded
        paths to {% url %}; this test exists so the conversion can be
        asserted independently of the actions' HTTP behavior.
        """
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/")
        # Reverse produces the same URL strings; assert presence.
        assert f"/t/{t.slug}/edit/".encode() in response.content
        assert f"/t/{t.slug}/delete/".encode() in response.content
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentDeleteView -v`
Expected: tests fail (404 — route not wired).

- [ ] **Step 3: Add `TournamentDeleteView`**

Append to `core/tournament_views.py`:

```python
from django.views.generic.edit import DeleteView


class TournamentDeleteView(HostRequiredMixin, DeleteView):
    """Delete a tournament. Host-only; audit-logged via django-auditlog."""

    model = Tournament
    template_name = "tournament/delete.html"
    slug_field = "slug"
    slug_url_kwarg = "slug"
    success_url = "/"
```

- [ ] **Step 4: Add the delete route**

Modify `core/tournament_urls.py` (final form):

```python
"""URL routes mounted at /t/<slug>/ for tournament-scope views (#10)."""

from django.urls import path

from core import tournament_views

app_name = "tournament"

urlpatterns = [
    path(
        "",
        tournament_views.TournamentDashboardView.as_view(),
        name="dashboard",
    ),
    path(
        "edit/",
        tournament_views.TournamentUpdateView.as_view(),
        name="edit",
    ),
    path(
        "delete/",
        tournament_views.TournamentDeleteView.as_view(),
        name="delete",
    ),
]
```

- [ ] **Step 5: Create the delete template**

Create `templates/tournament/delete.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_heading %}Delete {{ tournament.name }}?{% endblock %}

{% block tournament_content %}
<div class="alert alert-danger">
  <p class="mb-2"><strong>This cannot be undone.</strong></p>
  <p class="mb-0">
    Deleting this tournament will also delete all attached leagues,
    stages, teams, matches, and memberships. If you need a snapshot,
    export it from the dashboard first.
  </p>
</div>

<form method="post">
  {% csrf_token %}
  <button type="submit" class="btn btn-danger">Confirm delete</button>
  <a href="{% url 'tournament:dashboard' slug=tournament.slug %}"
     class="btn btn-link">Cancel</a>
</form>
{% endblock %}
```

- [ ] **Step 6: Switch the dashboard template to reverse URLs**

Edit `templates/tournament/dashboard.html`. Replace the two hard-coded paths in the `tournament_actions` block with `{% url %}` calls:

```html
{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-outline-primary btn-sm me-2"
       href="{% url 'tournament:edit' slug=tournament.slug %}">Edit</a>
    <a class="btn btn-outline-danger btn-sm"
       href="{% url 'tournament:delete' slug=tournament.slug %}">Delete</a>
  {% endif %}
{% endblock %}
```

The reverse produces the same URL strings, so the existing
`test_private_host_sees_dashboard_with_admin_actions` test (from Task 4)
keeps passing.

- [ ] **Step 7: Run the delete-view tests**

Run: `uv run pytest core/tests/test_tournament_views.py::TestTournamentDeleteView -v`
Expected: all 7 tests pass, including the audit-log assertion.

- [ ] **Step 8: Run the full core suite**

Run: `uv run pytest core/tests/ -q`
Expected: no regressions; full suite green.

- [ ] **Step 9: Run the full project test suite**

Run: `uv run pytest -q`
Expected: all tests pass across every package.

- [ ] **Step 10: Commit**

```bash
git add core/tournament_views.py core/tournament_urls.py templates/tournament/delete.html templates/tournament/dashboard.html core/tests/test_tournament_views.py
git commit -F - <<'EOF'
feat(core): add TournamentDeleteView at /t/<slug>/delete/ (#10)

Previously hosts who wanted to drop a tournament had to ask a site
admin; this commit ships the self-service delete flow with a POST-only
confirmation page and a real audit-log entry via django-auditlog.
With this, every acceptance criterion on #10 is now green.

- Add TournamentDeleteView (HostRequiredMixin + DeleteView); success
  redirects to / and django-auditlog records a DELETE entry with the
  acting user as actor (verified by test)
- Wire /t/<slug>/delete/ in core/tournament_urls.py; dashboard's
  Edit / Delete buttons switch from hard-coded paths to {% url %}
  calls now that both reverse targets exist
- Seven Client-driven tests: private-anon 404 / editor 403 / host
  GET confirmation / host POST delete + redirect + row removed /
  audit log entry exists with correct actor / POST on private-non-
  member 404 (no row removed) / dashboard buttons still render after
  the template switch
EOF
```

---

## Acceptance criteria check

Run after Task 7 completes:

- [ ] **`uv run pytest -q`** — full suite green.
- [ ] **Issue #10 acceptance criteria:**
  - Region admin can create a tournament in their region; becomes host automatically — ✓ Task 5 `test_region_admin_creates_tournament_and_becomes_host`.
  - Host can edit name, slug, dates, timezone, points scheme, `is_public`, `has_third_place_match`, description — ✓ Task 6 `test_host_can_save_changes` + `TournamentUpdateForm.Meta.fields`.
  - Slug validation: unique, URL-safe, routed at `/t/<slug>/` — ✓ Task 5 `test_invalid_slug_re_renders_form` + `test_duplicate_slug_re_renders_form`; route set by root URLconf.
  - Dashboard view at `/t/<slug>/` lists leagues + quick navigation — ✓ Task 4 dashboard template + `nav_items` helper.
  - Delete requires confirm + host role; audit-logged — ✓ Task 7 `test_host_sees_confirmation_page_on_get` + `test_host_can_delete_on_post` + `test_delete_is_audit_logged`.
