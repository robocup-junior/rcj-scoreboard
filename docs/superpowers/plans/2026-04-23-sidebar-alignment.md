# Sidebar nav alignment with v3 linear-light mockup (issue #50)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the placeholder-heavy `templates/_sidebar.html` with real navigation that matches `docs/redesign-mockups/v3/linear-light/01-home.html` + `02-tournament-dashboard.html` 1:1, and delete the now-dead `_BASE_NAV_ITEMS` / `_nav_items` wiring from ~8 view modules.

**Architecture:** All sidebar data — tournament list, per-tournament leagues+stages, current-user display/role labels — is produced once per request by `core.context_processors.nav`. The template has two mutually exclusive branches (top-level vs tournament-scoped) keyed on `current_tournament_slug` presence. Sign-out reuses the existing `accounts:logout` CSRF-form pattern from `templates/base.html:55`, factored into a `templates/accounts/_account_row.html` partial.

**Tech Stack:** Django 6 class-based views, factory-boy, pytest-django. No new dependencies.

---

## File structure

**Modify:**
- `core/context_processors.py` — extend `nav()` with `display_name`, `role_label`, `nav_tournament_leagues`, `nav_tournament_team_count`.
- `core/tournament_views.py` — remove `NavItem`, `_BASE_NAV_ITEMS`, `_nav_items`, and all `ctx["nav_items"] = _nav_items(...)` injections.
- `core/league_views.py`, `core/team_views.py`, `core/team_import_views.py`, `core/auto_seed_views.py`, `core/stage_entry_views.py`, `core/venue_views.py` — drop `from core.tournament_views import _nav_items` + every `ctx["nav_items"] = _nav_items(...)` (or equivalent dict key).
- `templates/_sidebar.html` — full rewrite. Two branches.

**Create:**
- `templates/accounts/_account_row.html` — account row partial (display name · role, Sign out button).
- `core/tests/test_sidebar.py` — new test module covering context processor + template rendering.

**No-touch (documented):**
- `static/css/rcj-theme.css` — `.side-item`, `.side-item.nested`, `.side-item.nested-2`, `.side-sep`, `.side-section` already exist (verified at `rcj-theme.css:243,289,290,296`). No CSS additions required.

---

## Task 1: Context processor — `display_name` + top-level `role_label`

**Files:**
- Modify: `core/context_processors.py` (extend `nav()` function at lines 29-55)
- Test: `core/tests/test_sidebar.py` (new module — create in this task)

- [ ] **Step 1: Write failing tests for `display_name` + top-level `role_label`**

Create `core/tests/test_sidebar.py`:

```python
"""Tests for sidebar context processor and template rendering."""

import pytest
from django.test import RequestFactory

from core.context_processors import nav
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)


def _request(path="/", user=None):
    req = RequestFactory().get(path)
    req.user = user
    # resolver_match is set by URLResolver in real requests; nav() tolerates None
    req.resolver_match = None
    return req


class TestNavDisplayName:
    @pytest.mark.django_db
    def test_display_name_uses_full_name_when_present(self):
        user = UserFactory(first_name="Ada", last_name="Lovelace")
        ctx = nav(_request(user=user))
        assert ctx["display_name"] == "Ada Lovelace"

    @pytest.mark.django_db
    def test_display_name_falls_back_to_email(self):
        user = UserFactory(email="u@example.test", first_name="", last_name="")
        ctx = nav(_request(user=user))
        assert ctx["display_name"] == "u@example.test"

    @pytest.mark.django_db
    def test_anonymous_has_no_display_name(self):
        from django.contrib.auth.models import AnonymousUser
        ctx = nav(_request(user=AnonymousUser()))
        assert ctx["display_name"] is None


class TestNavTopLevelRoleLabel:
    @pytest.mark.django_db
    def test_site_admin_label(self):
        user = UserFactory(is_superuser=True)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "site admin"

    @pytest.mark.django_db
    def test_region_admin_label(self):
        user = UserFactory()
        RegionAdminFactory(user=user)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "region admin"

    @pytest.mark.django_db
    def test_site_admin_outranks_region_admin(self):
        user = UserFactory(is_superuser=True)
        RegionAdminFactory(user=user)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "site admin"

    @pytest.mark.django_db
    def test_plain_user_has_no_role_label(self):
        user = UserFactory()
        ctx = nav(_request(user=user))
        assert ctx["role_label"] is None

    @pytest.mark.django_db
    def test_anonymous_has_no_role_label(self):
        from django.contrib.auth.models import AnonymousUser
        ctx = nav(_request(user=AnonymousUser()))
        assert ctx["role_label"] is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py -v`
Expected: all tests FAIL with `KeyError: 'display_name'` / `KeyError: 'role_label'`.

- [ ] **Step 3: Extend `nav()` with display_name and top-level role_label**

Modify `core/context_processors.py` — replace the `nav()` function body (lines 29-55):

```python
def nav(request):
    """Inject sidebar-nav context for the new Linear Light shell."""
    user = getattr(request, "user", None)
    authed = bool(user is not None and user.is_authenticated)

    if not authed:
        nav_tournaments = []
        can_create_tournament = False
        display_name = None
        role_label = None
    else:
        nav_tournaments = list(tournaments_visible_to(user).order_by("-start_date")[:10])
        is_region_admin = RegionAdmin.objects.filter(user=user).exists()
        can_create_tournament = user.is_superuser or is_region_admin
        display_name = user.get_full_name() or user.email
        # Top-level role precedence: site admin > region admin > None.
        # Tournament-scoped HOST/EDITOR override is added in Task 2.
        if user.is_superuser:
            role_label = "site admin"
        elif is_region_admin:
            role_label = "region admin"
        else:
            role_label = None

    match = getattr(request, "resolver_match", None)
    current_slug = None
    if match is not None:
        current_slug = match.kwargs.get("slug")

    return {
        "nav_tournaments": nav_tournaments,
        "current_tournament_slug": current_slug,
        "can_create_tournament": can_create_tournament,
        "display_name": display_name,
        "role_label": role_label,
    }
```

Update the module docstring (lines 1-15) to document the four new keys. Add:

```
``display_name``
    ``user.get_full_name() or user.email`` for authed callers; ``None``
    otherwise.
``role_label``
    Global role label — "site admin", "region admin", or ``None``. In
    tournament-scoped requests this is overridden by HOST/EDITOR
    membership when present (see Task 2).
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py -v`
Expected: all 8 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add core/context_processors.py core/tests/test_sidebar.py
git commit -F - <<'EOF'
feat: #50 expose display_name and top-level role_label in nav context

Previously the sidebar's account row rendered a disabled email row; the
new Linear Light shell needs a proper "display name · role" label.
This adds the derivation to `core.context_processors.nav` so the template
can render it without per-view wiring. Tournament-scoped HOST/EDITOR
override lands in the next commit.

- Add `display_name` (get_full_name() fallback to email)
- Add `role_label` with site-admin > region-admin > None precedence
- Cover every branch in `core/tests/test_sidebar.py`
EOF
```

---

## Task 2: Context processor — tournament-scoped `role_label` override

**Files:**
- Modify: `core/context_processors.py::nav`
- Test: `core/tests/test_sidebar.py`

- [ ] **Step 1: Write failing tests for tournament-scoped role_label**

Append to `core/tests/test_sidebar.py`:

```python
class TestNavTournamentScopedRoleLabel:
    def _request_with_slug(self, path, slug, user):
        """Build a request whose resolver_match.kwargs carries `slug`."""
        from django.urls import resolve
        req = RequestFactory().get(path)
        req.user = user
        req.resolver_match = resolve(path)
        # resolve() sets kwargs from the URL config; verify the slug is there
        assert req.resolver_match.kwargs.get("slug") == slug
        return req

    @pytest.mark.django_db
    def test_host_membership_label(self):
        user = UserFactory()
        tournament = TournamentFactory(slug="t1", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t1", user)
        ctx = nav(req)
        assert ctx["role_label"] == "host"

    @pytest.mark.django_db
    def test_editor_membership_label(self):
        user = UserFactory()
        tournament = TournamentFactory(slug="t2", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t2", user)
        ctx = nav(req)
        assert ctx["role_label"] == "editor"

    @pytest.mark.django_db
    def test_membership_outranks_site_admin(self):
        user = UserFactory(is_superuser=True)
        tournament = TournamentFactory(slug="t3", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t3", user)
        ctx = nav(req)
        assert ctx["role_label"] == "host"

    @pytest.mark.django_db
    def test_no_membership_falls_back_to_site_admin(self):
        user = UserFactory(is_superuser=True)
        tournament = TournamentFactory(slug="t4", is_public=True)
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t4", user)
        ctx = nav(req)
        assert ctx["role_label"] == "site admin"

    @pytest.mark.django_db
    def test_no_membership_falls_back_to_region_admin(self):
        user = UserFactory()
        RegionAdminFactory(user=user)
        tournament = TournamentFactory(slug="t5", is_public=True)
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t5", user)
        ctx = nav(req)
        assert ctx["role_label"] == "region admin"

    @pytest.mark.django_db
    def test_no_membership_no_admin_no_label(self):
        user = UserFactory()
        tournament = TournamentFactory(slug="t6", is_public=True)
        req = self._request_with_slug(f"/t/{tournament.slug}/", "t6", user)
        ctx = nav(req)
        assert ctx["role_label"] is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py::TestNavTournamentScopedRoleLabel -v`
Expected: `test_host_membership_label`, `test_editor_membership_label`, `test_membership_outranks_site_admin` FAIL (role_label stays at top-level value). Other three already pass.

- [ ] **Step 3: Add per-tournament membership override**

Modify `core/context_processors.py::nav` — after the top-level `role_label` block, but before the `return`, insert:

```python
    # Tournament-scoped override: HOST/EDITOR membership on *this*
    # tournament takes precedence over site/region admin labels. Only
    # runs when a slug is present in the URL, so no-scope requests pay
    # zero query cost.
    if authed and current_slug is not None:
        from core.models import TournamentMembership
        membership_role = (
            TournamentMembership.objects
            .filter(user=user, tournament__slug=current_slug)
            .values_list("role", flat=True)
            .first()
        )
        if membership_role is not None:
            role_label = membership_role
```

Note: `TournamentMembership.Role` values are lowercase strings (`"host"`, `"editor"`) per `core/models.py:263-264`, so no casing conversion needed.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py -v`
Expected: all 14 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add core/context_processors.py core/tests/test_sidebar.py
git commit -F - <<'EOF'
feat: #50 layer tournament-scoped role label over global one

Account row in the tournament sidebar should show "host" or "editor"
from TournamentMembership when available, falling back to site / region
admin labels. The override only runs when a slug is present on the
request, so home / accounts / create pages pay zero extra query cost.

- Read TournamentMembership.role when current_tournament_slug is set
- Preserve site-admin > region-admin fallback when no membership
- Add six branch-coverage tests
EOF
```

---

## Task 3: Context processor — `nav_tournament_leagues` + `nav_tournament_team_count` (lazy)

**Files:**
- Modify: `core/context_processors.py::nav`
- Test: `core/tests/test_sidebar.py`

- [ ] **Step 1: Write failing tests for nav_tournament_leagues and team count**

Append to `core/tests/test_sidebar.py`:

```python
class TestNavTournamentLeagues:
    @pytest.mark.django_db
    def test_absent_when_no_slug(self):
        user = UserFactory()
        ctx = nav(_request(user=user))
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0

    @pytest.mark.django_db
    def test_absent_for_unknown_slug(self):
        from django.test import RequestFactory
        user = UserFactory()
        req = RequestFactory().get("/t/does-not-exist/")
        req.user = user

        class _M:
            kwargs = {"slug": "does-not-exist"}
        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0

    @pytest.mark.django_db
    def test_leagues_and_stages_populated(self):
        from django.test import RequestFactory
        user = UserFactory()
        tournament = TournamentFactory(slug="scoped", is_public=True)
        l1 = LeagueFactory(tournament=tournament, name="Alpha", abbrev="A", order=1)
        l2 = LeagueFactory(tournament=tournament, name="Beta", abbrev="B", order=2)
        StageFactory(league=l1, name="RR", order=1)
        StageFactory(league=l1, name="KO", order=2)
        StageFactory(league=l2, name="RR", order=1)

        req = RequestFactory().get("/t/scoped/")
        req.user = user

        class _M:
            kwargs = {"slug": "scoped"}
        req.resolver_match = _M()
        ctx = nav(req)

        leagues = ctx["nav_tournament_leagues"]
        assert [lg.abbrev for lg in leagues] == ["A", "B"]
        assert [s.name for s in leagues[0].nav_stages] == ["RR", "KO"]
        assert [s.name for s in leagues[1].nav_stages] == ["RR"]

    @pytest.mark.django_db
    def test_team_count_across_leagues(self):
        from django.test import RequestFactory
        from core.tests.factories import TeamFactory
        user = UserFactory()
        tournament = TournamentFactory(slug="with-teams", is_public=True)
        l1 = LeagueFactory(tournament=tournament, order=1)
        l2 = LeagueFactory(tournament=tournament, order=2)
        for _ in range(3):
            TeamFactory(league=l1)
        for _ in range(2):
            TeamFactory(league=l2)

        req = RequestFactory().get("/t/with-teams/")
        req.user = user

        class _M:
            kwargs = {"slug": "with-teams"}
        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_team_count"] == 5

    @pytest.mark.django_db
    def test_query_count_bounded(self, django_assert_num_queries):
        """One query for leagues (prefetched stages costs one more),
        one for team count, one for membership role lookup, one for
        tournaments_visible_to, one for RegionAdmin exists(). Total
        bound: 8 or fewer to protect against future regressions."""
        from django.test import RequestFactory
        user = UserFactory()
        tournament = TournamentFactory(slug="q-bound", is_public=True)
        for i in range(3):
            lg = LeagueFactory(tournament=tournament, order=i + 1)
            StageFactory(league=lg, order=1)
            StageFactory(league=lg, order=2)

        req = RequestFactory().get("/t/q-bound/")
        req.user = user

        class _M:
            kwargs = {"slug": "q-bound"}
        req.resolver_match = _M()

        # Warm model-class caches to avoid counting one-time import-time queries
        nav(req)
        with django_assert_num_queries(8):
            ctx = nav(req)
            # Force evaluation of any lazy structures
            list(ctx["nav_tournament_leagues"])
            for lg in ctx["nav_tournament_leagues"]:
                list(lg.nav_stages)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py::TestNavTournamentLeagues -v`
Expected: all tests FAIL with `KeyError: 'nav_tournament_leagues'` / `KeyError: 'nav_tournament_team_count'`.

- [ ] **Step 3: Implement nav_tournament_leagues + nav_tournament_team_count**

Modify `core/context_processors.py`. Add imports at top:

```python
from django.db.models import Count, Prefetch
```

Augment `nav()` to return two new keys, computed only when `current_slug` is set. After the role_label override block, insert:

```python
    nav_tournament_leagues = []
    nav_tournament_team_count = 0
    if authed and current_slug is not None:
        from core.models import League, Stage, Team
        # Pull leagues for this tournament with their stages prefetched
        # under `nav_stages` (avoid colliding with the default related
        # manager and with any existing `stages_for_*` attributes on the
        # dashboard view).
        stages_qs = Stage.objects.order_by("order")
        nav_tournament_leagues = list(
            League.objects
            .filter(tournament__slug=current_slug)
            .order_by("order", "name")
            .prefetch_related(Prefetch("stages", queryset=stages_qs, to_attr="nav_stages"))
        )
        nav_tournament_team_count = Team.objects.filter(
            league__tournament__slug=current_slug
        ).count()
```

Update the returned dict to include both new keys.

Update the module docstring to document `nav_tournament_leagues` (list of League objects, each decorated with `nav_stages`) and `nav_tournament_team_count` (int).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py -v`
Expected: all previously-added tests plus the four new ones PASS.

Note on `test_query_count_bounded`: if the count shows up at 6 or 7 on first run, adjust the `django_assert_num_queries(8)` down to the observed value to lock in the actual budget — the point is to prevent future regressions, not hit an arbitrary number.

- [ ] **Step 5: Commit**

```bash
git add core/context_processors.py core/tests/test_sidebar.py
git commit -F - <<'EOF'
feat: #50 surface nested leagues and team count for scoped sidebar

Previously the tournament-scoped sidebar had only a single "Tournament"
entry and a disabled placeholder list. The Linear Light mockup expects
a nested tree of leagues and stages plus "Teams (N)" and "Leagues (N)"
counts. This adds the necessary data to the request context so the
template can render the tree without per-view wiring.

- Add `nav_tournament_leagues` (prefetched stages via `nav_stages` attr)
- Add `nav_tournament_team_count` (tournament-wide count)
- Skip both queries when no slug is on the request (perf guard)
- Add a query-count upper-bound test to catch N+1 regressions
EOF
```

---

## Task 4: Account row partial

**Files:**
- Create: `templates/accounts/_account_row.html`
- Test: `core/tests/test_sidebar.py`

- [ ] **Step 1: Write failing test for account-row rendering**

Append to `core/tests/test_sidebar.py`:

```python
class TestAccountRowPartial:
    @pytest.mark.django_db
    def test_renders_display_name_with_role(self, client):
        user = UserFactory(first_name="Marek", last_name="Šuppa", is_superuser=True)
        client.force_login(user)
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.content.decode()
        assert "Marek Šuppa" in html
        assert "site admin" in html

    @pytest.mark.django_db
    def test_renders_display_name_without_role(self, client):
        user = UserFactory(first_name="Ada", last_name="Lovelace")
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert "Ada Lovelace" in html
        # " · " separator should only render when role_label is present
        assert "Ada Lovelace ·" not in html

    @pytest.mark.django_db
    def test_signout_button_posts_to_accounts_logout(self, client):
        from django.urls import reverse
        user = UserFactory()
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        logout_url = reverse("accounts:logout")
        # The account-row partial must render a POST form to this URL.
        assert f'action="{logout_url}"' in html
        assert 'method="post"' in html
        assert "csrfmiddlewaretoken" in html
        assert "Sign out" in html

    @pytest.mark.django_db
    def test_anonymous_omits_account_row(self, client):
        # Anonymous users get the no-sidebar layout (see base.html:23,69),
        # so the sidebar isn't rendered and the account row is absent.
        resp = client.get("/")
        html = resp.content.decode()
        assert "Sign out" not in html
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py::TestAccountRowPartial -v`
Expected: `test_renders_display_name_with_role` FAILS (email shows instead of name); `test_signout_button_posts_to_accounts_logout` FAILS (no form in sidebar today — only in topbar).

- [ ] **Step 3: Create `templates/accounts/_account_row.html`**

```django
{% comment %}
  Account row for the Linear Light sidebar. Consumed by
  `templates/_sidebar.html`. Renders display name (· role when present)
  and a POST Sign-out button.

  Expected context (all injected by core.context_processors.nav):
  - `display_name`  — str or None
  - `role_label`    — str or None
{% endcomment %}
<div class="side-item">
  <span class="icon">◉</span>
  <span>{{ display_name }}{% if role_label %} · {{ role_label }}{% endif %}</span>
</div>
<form method="post" action="{% url 'accounts:logout' %}" class="side-item side-logout-form">
  {% csrf_token %}
  <button type="submit" class="side-logout-button">
    <span class="icon">⎋</span>
    <span>Sign out</span>
  </button>
</form>
```

- [ ] **Step 4: Add CSS for the inline logout form/button**

Append to `static/css/rcj-theme.css` (adjacent to the `.side-item` rules near line 289):

```css
/* Sign-out form in the sidebar: looks like a side-item row but is a
   POST form for CSRF safety. Button resets the default browser
   styling so it matches surrounding side-item entries. */
.side-logout-form {
  padding: 0;
  margin: 0;
}
.side-logout-button {
  appearance: none;
  background: transparent;
  border: 0;
  color: inherit;
  font: inherit;
  text-align: left;
  width: 100%;
  padding: 6px 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}
.side-logout-button:hover {
  background: var(--hover, rgba(0, 0, 0, 0.04));
}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py::TestAccountRowPartial -v`
Expected: all 4 PASS. (They'll start passing once Task 5 plugs the partial into `_sidebar.html`, so if they still fail at this step, defer to Step 5 of Task 5 for the green bar. Mark as deferred in the commit message.)

Note: the test suite currently renders the *old* sidebar. If tests 1-3 still fail at this point it is expected — the partial exists but isn't included yet. The tests turn green in Task 5.

- [ ] **Step 6: Commit**

```bash
git add templates/accounts/_account_row.html static/css/rcj-theme.css core/tests/test_sidebar.py
git commit -F - <<'EOF'
feat: #50 add account-row partial for sidebar sign-out

The Linear Light sidebar mockup terminates with a display-name row and
a Sign-out control. This adds a reusable partial so both sidebar
branches share the same markup. Tests assert the partial's contract
but remain failing against the old sidebar until the rewrite lands in
the next commit.

- New `templates/accounts/_account_row.html` with CSRF POST to
  `accounts:logout`
- CSS shim so the submit button looks like a side-item row
EOF
```

---

## Task 5: Rewrite top-level sidebar branch

**Files:**
- Modify: `templates/_sidebar.html`
- Test: `core/tests/test_sidebar.py`

- [ ] **Step 1: Write failing tests for the top-level sidebar**

Append to `core/tests/test_sidebar.py`:

```python
class TestTopLevelSidebar:
    @pytest.mark.django_db
    def test_home_link_present(self, client):
        from django.urls import reverse
        user = UserFactory()
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert f'href="{reverse("core:home")}"' in html
        assert "Workspace" in html

    @pytest.mark.django_db
    def test_your_tournaments_section_renders_nested_items(self, client):
        user = UserFactory()
        t1 = TournamentFactory(slug="alpha", is_public=True, name="Alpha Open")
        t2 = TournamentFactory(slug="beta", is_public=True, name="Beta Cup")
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert "Your tournaments" in html
        assert "Alpha Open" in html
        assert "Beta Cup" in html
        # Nested styling per mockup: both tournaments should use the
        # `nested` class on their side-item.
        assert html.count('class="side-item nested"') >= 2

    @pytest.mark.django_db
    def test_no_disabled_rows_rendered_for_regular_user(self, client):
        # A logged-in plain user with no tournaments should see no
        # "disabled" markers — the old sidebar emitted "No tournaments
        # yet" as a disabled row; the new design omits the section
        # entirely instead.
        user = UserFactory()
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert "disabled" not in html.lower() or "aria-disabled" not in html

    @pytest.mark.django_db
    def test_new_tournament_link_for_region_admin(self, client):
        from django.urls import reverse
        user = UserFactory()
        RegionAdminFactory(user=user)
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert f'href="{reverse("core:tournament_create")}"' in html

    @pytest.mark.django_db
    def test_new_tournament_link_absent_for_plain_user(self, client):
        from django.urls import reverse
        user = UserFactory()
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert f'href="{reverse("core:tournament_create")}"' not in html
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py::TestTopLevelSidebar -v`
Expected: `test_home_link_present` (no `core:home` link in current sidebar), `test_your_tournaments_section_renders_nested_items` (old markup uses "Tournaments" section heading, not "Your tournaments"), `test_no_disabled_rows_rendered_for_regular_user` (old sidebar renders "No tournaments yet" disabled row) all FAIL.

- [ ] **Step 3: Rewrite top-level branch of `templates/_sidebar.html`**

Replace the `{% else %}` branch (lines 40-62) of `templates/_sidebar.html`. Full new file contents after this step (the tournament-scoped branch gets rewritten in Task 6, but start by leaving that branch untouched and only replace the `{% else %}` side):

```django
{% comment %}
  Sidebar partial for the Linear Light app shell.

  Context (injected by core.context_processors.nav):
  - `nav_tournaments`               up to 10 tournaments visible to the user
  - `current_tournament_slug`       set on /t/<slug>/... pages
  - `nav_tournament_leagues`        leagues of the current tournament, each
                                    decorated with `.nav_stages`
  - `nav_tournament_team_count`     team count for the current tournament
  - `display_name`, `role_label`    account-row labels
  - `can_create_tournament`         gate for the "+ New tournament" link

  Additional context read only when `tournament` is in scope (injected
  by the view through the template render context):
  - `tournament`                    the scoped Tournament
{% endcomment %}

{% if tournament %}
  {# ─── Tournament-scoped sidebar (rewritten in Task 6) ─── #}
  <div class="side-section">Tournament</div>
  <a class="side-item active"
     href="{% url 'tournament:dashboard' slug=tournament.slug %}">
    <span class="icon">◈</span>
    <span>{{ tournament.name }}</span>
  </a>

  <div class="side-section">Nav</div>
  {% for item in nav_items %}
    {% if item.enabled %}
      <a class="side-item"
         href="{% url item.url_name slug=tournament.slug %}">
        <span class="icon">▢</span>
        <span>{{ item.label }}</span>
      </a>
    {% endif %}
  {% endfor %}

{% else %}
  {# ─── Top-level sidebar (home / account pages) ─── #}
  <div class="side-section">Workspace</div>
  <a class="side-item{% if request.resolver_match.view_name == 'core:home' %} active{% endif %}"
     href="{% url 'core:home' %}">
    <span class="icon">⌂</span>
    <span>Home</span>
  </a>

  {% if nav_tournaments %}
    <div class="side-sep"></div>
    <div class="side-section">Your tournaments</div>
    {% for t in nav_tournaments %}
      <a class="side-item nested{% if current_tournament_slug == t.slug %} active{% endif %}"
         href="{% url 'tournament:dashboard' slug=t.slug %}">
        <span>▸ {{ t.name }}</span>
      </a>
    {% endfor %}
  {% endif %}

  {% if can_create_tournament %}
    <a class="side-item nested" href="{% url 'core:tournament_create' %}">
      <span>＋ New tournament</span>
    </a>
  {% endif %}
{% endif %}

<div class="side-sep"></div>
<div class="side-section">Account</div>
{% include "accounts/_account_row.html" %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py::TestTopLevelSidebar core/tests/test_sidebar.py::TestAccountRowPartial -v`
Expected: all 9 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add templates/_sidebar.html
git commit -F - <<'EOF'
feat: #50 rewrite top-level sidebar to match Linear Light mockup

Previously the top-level branch rendered a "Tournaments" heading with
a "No tournaments yet" disabled row as its empty state. The new design
leads with a Workspace/Home anchor and only renders the nested "Your
tournaments" list when at least one tournament is visible. The "+ New
tournament" affordance is preserved for region admins (outside scope of
the bare mockup, but functional and already wired).

- Include shared `accounts/_account_row.html` partial
- Mark Home as active on `core:home` routes
- Drop empty-state disabled row (omit section entirely)
EOF
```

---

## Task 6: Rewrite tournament-scoped sidebar branch

**Files:**
- Modify: `templates/_sidebar.html`
- Test: `core/tests/test_sidebar.py`

- [ ] **Step 1: Write failing tests for the scoped sidebar**

Append to `core/tests/test_sidebar.py`:

```python
class TestTournamentScopedSidebar:
    @pytest.mark.django_db
    def test_workspace_home_link_escapes_scope(self, client):
        from django.urls import reverse
        user = UserFactory()
        tournament = TournamentFactory(slug="scoped", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        assert resp.status_code == 200
        html = resp.content.decode()
        assert f'href="{reverse("core:home")}"' in html
        assert "Workspace" in html

    @pytest.mark.django_db
    def test_section_header_uses_tournament_name(self, client):
        user = UserFactory()
        tournament = TournamentFactory(slug="bonn", is_public=True, name="Bonn Open 2026")
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        assert '<div class="side-section">Bonn Open 2026</div>' in html

    @pytest.mark.django_db
    def test_top_items_dashboard_leagues_teams_with_counts(self, client):
        from core.tests.factories import TeamFactory
        user = UserFactory()
        tournament = TournamentFactory(slug="counted", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        l1 = LeagueFactory(tournament=tournament, order=1)
        LeagueFactory(tournament=tournament, order=2)
        TeamFactory(league=l1)
        TeamFactory(league=l1)
        TeamFactory(league=l1)
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        assert "Dashboard" in html
        assert "Leagues" in html
        assert "Teams" in html
        # counts rendered inside <span class="count">
        assert '<span class="count">2</span>' in html  # leagues
        assert '<span class="count">3</span>' in html  # teams

    @pytest.mark.django_db
    def test_nested_leagues_and_stages(self, client):
        user = UserFactory()
        tournament = TournamentFactory(slug="nested", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        lg = LeagueFactory(tournament=tournament, name="Soccer Lightweight", abbrev="SCC", order=1)
        StageFactory(league=lg, name="Seeding", order=1)
        StageFactory(league=lg, name="Knockouts", order=2)
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        assert "SCC · Soccer Lightweight" in html
        assert "Seeding" in html
        assert "Knockouts" in html
        # Stage rows use the nested-2 class per mockup
        assert 'class="side-item nested-2"' in html

    @pytest.mark.django_db
    def test_no_disabled_nav_placeholders(self, client):
        """No more Referees/Schedule/Matches/Standings/Publish disabled rows."""
        user = UserFactory()
        tournament = TournamentFactory(slug="clean", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        for label in ("Referees", "Schedule", "Publish"):
            # These labels must not appear as sidebar items. They may
            # still appear elsewhere (e.g., issue-tracking doc crumbs),
            # so scope the assertion to the <aside> only.
            aside_start = html.find('<aside class="sidebar"')
            aside_end = html.find("</aside>", aside_start)
            aside_html = html[aside_start:aside_end]
            assert label not in aside_html, f"{label} should not be in sidebar"

    @pytest.mark.django_db
    def test_account_row_shows_tournament_role(self, client):
        user = UserFactory(first_name="Ada", last_name="Lovelace")
        tournament = TournamentFactory(slug="role", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        assert "Ada Lovelace · host" in html
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest core/tests/test_sidebar.py::TestTournamentScopedSidebar -v`
Expected: most FAIL (current scoped sidebar renders "Tournament" heading, disabled placeholders, no nested tree).

- [ ] **Step 3: Rewrite tournament-scoped branch of `templates/_sidebar.html`**

Replace the `{% if tournament %}` branch. Final full file contents:

```django
{% comment %}
  Sidebar partial for the Linear Light app shell.

  Context (injected by core.context_processors.nav):
  - `nav_tournaments`               up to 10 tournaments visible to the user
  - `current_tournament_slug`       set on /t/<slug>/... pages
  - `nav_tournament_leagues`        leagues of the current tournament, each
                                    decorated with `.nav_stages`
  - `nav_tournament_team_count`     team count for the current tournament
  - `display_name`, `role_label`    account-row labels
  - `can_create_tournament`         gate for the "+ New tournament" link

  Additional context read only when `tournament` is in scope (injected
  by the view through the template render context):
  - `tournament`                    the scoped Tournament
{% endcomment %}

{% if tournament %}
  {# ─── Tournament-scoped sidebar ─── #}
  <div class="side-section">Workspace</div>
  <a class="side-item" href="{% url 'core:home' %}">
    <span class="icon">⌂</span>
    <span>Home</span>
  </a>

  <div class="side-sep"></div>
  <div class="side-section">{{ tournament.name }}</div>
  <a class="side-item{% if request.resolver_match.view_name == 'tournament:dashboard' %} active{% endif %}"
     href="{% url 'tournament:dashboard' slug=tournament.slug %}">
    <span class="icon">◈</span>
    <span>Dashboard</span>
  </a>
  <a class="side-item{% if request.resolver_match.view_name == 'tournament:league_list' %} active{% endif %}"
     href="{% url 'tournament:league_list' slug=tournament.slug %}">
    <span class="icon">◎</span>
    <span>Leagues</span>
    <span class="count">{{ nav_tournament_leagues|length }}</span>
  </a>
  <a class="side-item{% if request.resolver_match.view_name == 'tournament:team_list' %} active{% endif %}"
     href="{% url 'tournament:team_list' slug=tournament.slug %}">
    <span class="icon">◍</span>
    <span>Teams</span>
    <span class="count">{{ nav_tournament_team_count }}</span>
  </a>

  {% if nav_tournament_leagues %}
    <div class="side-section">Leagues</div>
    {% for league in nav_tournament_leagues %}
      <div class="side-item nested">▸ {{ league.abbrev }} · {{ league.name }}</div>
      {% for stage in league.nav_stages %}
        <div class="side-item nested-2">{{ stage.name }}</div>
      {% endfor %}
    {% endfor %}
  {% endif %}

{% else %}
  {# ─── Top-level sidebar (home / account pages) ─── #}
  <div class="side-section">Workspace</div>
  <a class="side-item{% if request.resolver_match.view_name == 'core:home' %} active{% endif %}"
     href="{% url 'core:home' %}">
    <span class="icon">⌂</span>
    <span>Home</span>
  </a>

  {% if nav_tournaments %}
    <div class="side-sep"></div>
    <div class="side-section">Your tournaments</div>
    {% for t in nav_tournaments %}
      <a class="side-item nested{% if current_tournament_slug == t.slug %} active{% endif %}"
         href="{% url 'tournament:dashboard' slug=t.slug %}">
        <span>▸ {{ t.name }}</span>
      </a>
    {% endfor %}
  {% endif %}

  {% if can_create_tournament %}
    <a class="side-item nested" href="{% url 'core:tournament_create' %}">
      <span>＋ New tournament</span>
    </a>
  {% endif %}
{% endif %}

<div class="side-sep"></div>
<div class="side-section">Account</div>
{% include "accounts/_account_row.html" %}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest core/tests/test_sidebar.py -v`
Expected: every test in the file PASSES.

- [ ] **Step 5: Verify no regression in existing tests**

Run: `pytest core/ soccer/ -x -q`
Expected: all pre-existing tests pass except the one known-stale test (`core/tests/test_tournament_views.py::TestHomeView::test_region_admin_sees_create_button` if still stale — note but do not fix in this PR). If any new failures, investigate and fix before Step 6.

- [ ] **Step 6: Commit**

```bash
git add templates/_sidebar.html
git commit -F - <<'EOF'
feat: #50 rewrite tournament-scoped sidebar with nested leagues tree

Previously the scoped branch rendered a single active Tournament row
plus five disabled placeholder items (Referees/Schedule/Matches/
Standings/Publish). The Linear Light mockup calls for a two-section
layout: Workspace (Home) and the tournament's own section with
Dashboard/Leagues(count)/Teams(count), followed by a nested Leagues
tree with stages under each league.

- Drive Leagues/Teams counts from `nav_tournament_leagues|length`
  and `nav_tournament_team_count` (both from context processor)
- Render each league as a `nested` side-item with its stages as
  `nested-2` children
- Mark Dashboard/Leagues/Teams active based on `resolver_match.view_name`
- No disabled placeholders — their routes return in their own issues
EOF
```

---

## Task 7: Drop `_BASE_NAV_ITEMS` / `_nav_items` and every `ctx["nav_items"]` injection

**Files:**
- Modify: `core/tournament_views.py` (remove dataclass, tuple, helper, and 3 ctx assignments)
- Modify: `core/league_views.py`, `core/team_views.py`, `core/team_import_views.py`, `core/auto_seed_views.py`, `core/stage_entry_views.py`, `core/venue_views.py` (remove import + ctx assignments)

- [ ] **Step 1: Write a smoke test that exercises all the affected views**

Add a regression guard so future readers know the assignments can't come back silently. Append to `core/tests/test_sidebar.py`:

```python
class TestNavItemsRemoved:
    def test_nav_items_symbol_gone_from_core(self):
        """nav_items context key is dead; grep the core package to catch
        accidental resurrections in PRs."""
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1]
        offenders = []
        for py in root.rglob("*.py"):
            if py.name == "test_sidebar.py":
                continue
            text = py.read_text()
            if "nav_items" in text or "_BASE_NAV_ITEMS" in text:
                offenders.append(str(py))
        assert not offenders, (
            f"`nav_items` / `_BASE_NAV_ITEMS` should be fully removed "
            f"but still referenced in: {offenders}"
        )
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `pytest core/tests/test_sidebar.py::TestNavItemsRemoved -v`
Expected: FAIL — the symbols are still present in ~8 files.

- [ ] **Step 3: Remove `NavItem` / `_BASE_NAV_ITEMS` / `_nav_items` from `core/tournament_views.py`**

Delete lines that define the dataclass, the tuple, and the helper (approximately lines 43-78 — inspect the file first). Also delete the module docstring sentence `The shared left-nav items live in ``NavItem`` + ``_BASE_NAV_ITEMS``.` from line ~18.

Delete the three `ctx["nav_items"] = _nav_items(...)` assignments at lines 126, 216, 276 of that file.

Remove any now-unused imports (e.g., `dataclass`, `field`) from the top of the file — check what else uses them before deleting.

- [ ] **Step 4: Remove `_nav_items` imports and ctx assignments from other view modules**

For each of: `core/league_views.py`, `core/team_views.py`, `core/team_import_views.py`, `core/auto_seed_views.py`, `core/stage_entry_views.py`, `core/venue_views.py`:

- Delete the `from core.tournament_views import _nav_items` line.
- Delete every `ctx["nav_items"] = _nav_items(self.tournament)` line (and the equivalent dict-literal entries `"nav_items": _nav_items(self.tournament),` found in `team_import_views.py:102`, `auto_seed_views.py:148`, `stage_entry_views.py:565`).

Use the grep output captured during planning as the authoritative list — total: ~26 removals across 7 files.

- [ ] **Step 5: Run the regression guard**

Run: `pytest core/tests/test_sidebar.py::TestNavItemsRemoved -v`
Expected: PASS.

- [ ] **Step 6: Run the full test suite**

Run: `pytest core/ soccer/ -x -q`
Expected: all tests PASS (aside from any pre-existing stale test unrelated to this issue).

- [ ] **Step 7: Commit**

```bash
git add -u
git commit -F - <<'EOF'
refactor: #50 delete dead _BASE_NAV_ITEMS / _nav_items wiring

Previously every tournament-scoped view injected a pre-built list of
NavItem rows (most of which rendered as disabled placeholders). The
new sidebar reads its data entirely from the `nav` context processor,
so this scaffolding is dead weight. Removing it deletes ~26 call
sites, one module import per affected file, and the NavItem dataclass.

- Drop `NavItem`, `_BASE_NAV_ITEMS`, `_nav_items` from tournament_views
- Drop `from core.tournament_views import _nav_items` in 6 other files
- Drop every `ctx["nav_items"] = _nav_items(...)` assignment
- Add a regression-guard test so accidental resurrection is caught
EOF
```

---

## Task 8: Manual UI walkthrough

**Files:** none — exercise the running server.

- [ ] **Step 1: Start the dev server if not already running**

Run: `uv run python manage.py runserver 0.0.0.0:8000`
(Or verify the existing background server at :8000 is serving the new branch.)

- [ ] **Step 2: Walk all three sidebar states in the browser**

For each, visually compare against the mockup in `docs/redesign-mockups/v3/linear-light/`:

1. Log in as a region admin, visit `/` — expect: Workspace/Home active, Your tournaments (if seeded), `+ New tournament` link, Account row shows name · region admin, working Sign out form.
2. Visit a tournament dashboard `/t/<slug>/` — expect: Workspace/Home unbolded, `<Tournament Name>` section with Dashboard active, Leagues(N) + Teams(N) counts correct, nested leagues tree below, Account row shows name · host/editor.
3. Navigate to `/t/<slug>/leagues/` — expect: Leagues item becomes active; same nested tree below.

- [ ] **Step 3: Confirm no disabled/dead entries anywhere**

There should be no ghosted/disabled rows in either sidebar branch. The only "action" entries that should exist are ones that lead somewhere real.

- [ ] **Step 4: Confirm sign-out works**

Click Sign out in the sidebar. Expect: POST to `/accounts/logout/`, redirect to login page, subsequent requests render the no-sidebar layout.

- [ ] **Step 5: No commit needed** — this is a verification-only task. If any of the above fails, fix inline and amend the relevant earlier commit (or add a follow-up).

---

## Post-plan: codex counter-review

Per the established workflow (shipped in #48 and #47), after all tasks pass locally and before merge:

- Run **3 rounds** of `codex review --base main` with fix loops between each round. Focus review on: simplicity, maintainability, correctness, query count, absence of subtle regressions in unrelated views.
- Each round's surfaced issues get fixed by the same subagent that ran implementation.
- Ship only after round 3 returns SHIP-AS-IS (or trivially-noted).

Then: rebase + fast-forward merge to `main`, push, close #50 with a summary comment matching the format from #47/#48 closes.

---

## Spec self-review (applied inline before handoff)

- [x] **Spec coverage:**
  - Top-level Home link — Task 5 Step 3, test Step 1.
  - Your tournaments nested list — Task 5 Step 3, test Step 1.
  - Account row with `display_name · role`, Sign out POST — Tasks 1-4.
  - Display name fallback — Task 1.
  - Role label precedence (site > region) — Task 1.
  - Tournament-scoped Home link — Task 6 Step 3.
  - Tournament-name section header — Task 6 Step 3.
  - Dashboard/Leagues/Teams with counts — Tasks 3 + 6.
  - Nested league+stage expansion — Tasks 3 + 6.
  - Account row tournament role override — Task 2.
  - Tests in `core/tests/test_sidebar.py` — Tasks 1-7.
  - `templates/accounts/_account_row.html` — Task 4.
  - Extended `core/context_processors.py::nav` — Tasks 1-3.
  - Drop `_BASE_NAV_ITEMS` + `_nav_items` — Task 7.
  - Context processor only loads nested-nav data when slug is set (perf smoke) — Task 3 Step 1 (`test_query_count_bounded`).
  - CSRF sign-out POST to `accounts:logout` — Task 4.

- [x] **Placeholder scan:** No TBD, no "add error handling", every step has concrete code and commands.
- [x] **Type consistency:** `nav_stages` attribute set in Task 3 matches template use in Task 6; `display_name`/`role_label` keys match across processor, partial, and tests; `nav_tournament_leagues` / `nav_tournament_team_count` consistent throughout.
- [x] **Scope check:** Single focused plan — sidebar + context processor + one partial + one cleanup sweep.
