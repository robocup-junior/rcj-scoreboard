"""Tests for sidebar context processor and template rendering."""

import pytest
from django.test import RequestFactory

from core.context_processors import nav
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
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


class TestNavTournamentOrdering:
    @pytest.mark.django_db
    def test_tie_date_ordering_is_deterministic(self):
        """Tournaments with the same start_date must be returned in a
        stable order (name, then id) so the sidebar list is reproducible
        across calls."""
        import datetime

        user = UserFactory(is_superuser=True)
        same_date = datetime.date(2025, 1, 1)
        TournamentFactory(slug="zz", name="Zeta Cup", start_date=same_date, is_public=True)
        TournamentFactory(slug="mm", name="Mu Open", start_date=same_date, is_public=True)
        TournamentFactory(slug="aa", name="Alpha Cup", start_date=same_date, is_public=True)

        req = _request(user=user)
        ctx1 = nav(req)
        ctx2 = nav(req)

        names1 = [t.name for t in ctx1["nav_tournaments"]]
        names2 = [t.name for t in ctx2["nav_tournaments"]]
        assert names1 == names2, "nav_tournaments order changed between calls"
        # Stable secondary sort is by name ascending
        assert names1 == sorted(names1), "nav_tournaments should be sorted by name when dates tie"


class TestNavTournamentLeagues:
    @pytest.mark.django_db
    def test_absent_when_no_slug(self):
        user = UserFactory()
        ctx = nav(_request(user=user))
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0

    @pytest.mark.django_db
    def test_absent_for_unknown_slug(self):
        user = UserFactory()
        req = RequestFactory().get("/t/does-not-exist/")
        req.user = user

        class _M:
            namespace = "tournament"
            kwargs = {"slug": "does-not-exist"}

        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0

    @pytest.mark.django_db
    def test_leagues_and_stages_populated(self):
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
            namespace = "tournament"
            kwargs = {"slug": "scoped"}

        req.resolver_match = _M()
        ctx = nav(req)

        leagues = ctx["nav_tournament_leagues"]
        assert [lg.abbrev for lg in leagues] == ["A", "B"]
        assert [s.name for s in leagues[0].nav_stages] == ["RR", "KO"]
        assert [s.name for s in leagues[1].nav_stages] == ["RR"]

    @pytest.mark.django_db
    def test_team_count_across_leagues(self):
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
            namespace = "tournament"
            kwargs = {"slug": "with-teams"}

        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_team_count"] == 5

    @pytest.mark.django_db
    def test_query_count_bounded(self, django_assert_num_queries):
        """Ceiling contract for `nav()` on a tournament-scoped request.

        Asserts the exact query count (7) to catch both N+1 regressions
        (too many queries) and silent over-eager re-querying. The goal
        is a stable upper bound: if you see this test fail after a
        legitimate simplification drops the count to 6, lower the
        assertion; if a new feature pushes it to 8, reconsider whether
        the extra query is justified rather than padding this number.

        The 7 queries are: (1) tournaments_visible_to SELECT,
        (2) RegionAdmin exists, (3) TournamentMembership role lookup,
        (4) League SELECT, (5) Stage prefetch, (6) Team count,
        (7) Referee exists (for nav_my_matches_url)."""
        user = UserFactory()
        tournament = TournamentFactory(slug="q-bound", is_public=True)
        for i in range(3):
            lg = LeagueFactory(tournament=tournament, order=i + 1)
            StageFactory(league=lg, order=1)
            StageFactory(league=lg, order=2)

        req = RequestFactory().get("/t/q-bound/")
        req.user = user

        class _M:
            namespace = "tournament"
            kwargs = {"slug": "q-bound"}

        req.resolver_match = _M()

        # Warm model-class caches to avoid counting one-time import-time queries
        nav(req)
        with django_assert_num_queries(7):
            ctx = nav(req)
            # Force evaluation of any lazy structures
            list(ctx["nav_tournament_leagues"])
            for lg in ctx["nav_tournament_leagues"]:
                list(lg.nav_stages)

    @pytest.mark.django_db
    def test_non_tournament_namespace_does_not_populate_leagues(self):
        """A request with resolver_match.namespace != 'tournament' but a
        'slug' kwarg must NOT populate nav_tournament_leagues — the slug
        belongs to a different URL domain (e.g. /articles/<slug>/)."""
        user = UserFactory()
        tournament = TournamentFactory(slug="other-slug", is_public=True)
        LeagueFactory(tournament=tournament, order=1)

        req = RequestFactory().get("/some-other-path/other-slug/")
        req.user = user

        class _M:
            namespace = "articles"  # not "tournament"
            kwargs = {"slug": "other-slug"}

        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_leagues"] == [], (
            "nav_tournament_leagues must stay empty when namespace != 'tournament'"
        )
        assert ctx["current_tournament_slug"] is None, (
            "current_tournament_slug must be None when namespace != 'tournament'"
        )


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
        TournamentFactory(slug="alpha", is_public=True, name="Alpha Open")
        TournamentFactory(slug="beta", is_public=True, name="Beta Cup")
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
        # Scope check to the sidebar <aside> to avoid colliding with
        # unrelated "disabled" tokens elsewhere.
        aside_start = html.find('<aside class="sidebar"')
        aside_end = html.find("</aside>", aside_start)
        aside_html = html[aside_start:aside_end]
        assert "disabled" not in aside_html.lower()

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
    def test_your_tournaments_section_shown_for_region_admin_with_no_tournaments(self, client):
        """Region admin with zero tournaments still sees the 'Your tournaments'
        section header — it should not be silently omitted just because the
        list is empty when the create button is present."""
        user = UserFactory()
        RegionAdminFactory(user=user)
        # No TournamentFactory call — zero visible tournaments.
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert "Your tournaments" in html

    @pytest.mark.django_db
    def test_new_tournament_link_absent_for_plain_user(self, client):
        from django.urls import reverse

        user = UserFactory()
        client.force_login(user)
        resp = client.get("/")
        html = resp.content.decode()
        assert f'href="{reverse("core:tournament_create")}"' not in html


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
        """No more Schedule/Matches/Standings/Publish disabled rows.

        (Referees was previously a disabled placeholder too; it is now a
        real, host-reachable nav link — see
        ``test_referees_nav_link_present`` — so it is no longer forbidden.)
        """
        user = UserFactory()
        tournament = TournamentFactory(slug="clean", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        aside_start = html.find('<aside class="sidebar"')
        aside_end = html.find("</aside>", aside_start)
        aside_html = html[aside_start:aside_end]
        for label in ("Schedule", "Publish"):
            assert label not in aside_html, f"{label} should not be in sidebar"

    @pytest.mark.django_db
    def test_referees_nav_link_present(self, client):
        """The Referees row is a real link to the tournament referee list."""
        user = UserFactory()
        tournament = TournamentFactory(slug="refnav", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        aside_start = html.find('<aside class="sidebar"')
        aside_end = html.find("</aside>", aside_start)
        aside_html = html[aside_start:aside_end]
        assert "Referees" in aside_html
        assert f"/t/{tournament.slug}/referees/" in aside_html

    @pytest.mark.django_db
    def test_account_row_shows_tournament_role(self, client):
        user = UserFactory(first_name="Ada", last_name="Lovelace")
        tournament = TournamentFactory(slug="role", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        assert "Ada Lovelace · host" in html


class TestNavTournamentScopedNamespaces:
    """Guards against a narrow namespace whitelist regression.

    Every URL mounted under `/t/<slug>/` in rcj_scoreboard/urls.py must
    be treated as tournament-scoped by `nav`, regardless of which league
    app owns the view (core.tournament_urls → "tournament", soccer.urls
    → "soccer", etc.)."""

    @pytest.mark.django_db
    def test_soccer_results_entry_is_tournament_scoped(self):
        from django.test import RequestFactory
        from django.urls import resolve

        user = UserFactory()
        tournament = TournamentFactory(slug="soccer-scope", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        LeagueFactory(tournament=tournament, abbrev="IR", order=1)

        path = f"/t/{tournament.slug}/matches/enter/"
        req = RequestFactory().get(path)
        req.user = user
        req.resolver_match = resolve(path)
        # Sanity: we're actually hitting a soccer namespace
        assert req.resolver_match.namespace == "soccer"
        assert req.resolver_match.kwargs.get("slug") == tournament.slug

        ctx = nav(req)
        # Tournament-scoped data must populate
        assert ctx["current_tournament_slug"] == tournament.slug
        assert ctx["role_label"] == "host"  # membership override wins
        assert len(ctx["nav_tournament_leagues"]) == 1

    @pytest.mark.django_db
    def test_tournament_dashboard_is_tournament_scoped(self):
        from django.test import RequestFactory
        from django.urls import resolve

        user = UserFactory()
        tournament = TournamentFactory(slug="tournament-scope", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="editor")

        path = f"/t/{tournament.slug}/"
        req = RequestFactory().get(path)
        req.user = user
        req.resolver_match = resolve(path)
        assert req.resolver_match.namespace == "tournament"

        ctx = nav(req)
        assert ctx["current_tournament_slug"] == tournament.slug
        assert ctx["role_label"] == "editor"


class TestNavItemsRemoved:
    def test_no_production_module_references_nav_items(self):
        """Structural check: no .py file in core/ imports `_nav_items`,
        defines `_BASE_NAV_ITEMS`, calls `_nav_items(...)`, or assigns
        `"nav_items"` as a template-context dict key. Also checks for
        attribute access (`.attr`) and keyword args (`kwarg=`) that
        reference these names, and greps templates for `nav_items`.

        This catches accidental resurrections without false-positiving
        on the string appearing inside docstrings, comments, or — yes —
        this very test's description.
        """
        import ast
        import pathlib

        _BANNED_NAMES = frozenset({"_nav_items", "_BASE_NAV_ITEMS", "NavItem"})

        root = pathlib.Path(__file__).resolve().parents[1]
        offenders: list[str] = []

        for py in root.rglob("*.py"):
            # Skip the test file itself and any __pycache__
            if py.name == "test_sidebar.py" or "__pycache__" in py.parts:
                continue
            try:
                tree = ast.parse(py.read_text())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                # `from core.views.tournament import _nav_items`
                if isinstance(node, ast.ImportFrom) and any(
                    alias.name == "_nav_items" for alias in node.names
                ):
                    offenders.append(f"{py}:{node.lineno} (import _nav_items)")
                # `_nav_items`, `_BASE_NAV_ITEMS`, or `NavItem` as a bare name
                if isinstance(node, ast.Name) and node.id in _BANNED_NAMES:
                    offenders.append(f"{py}:{node.lineno} (name {node.id})")
                # `core.tournament_views._nav_items` (attribute access)
                if isinstance(node, ast.Attribute) and node.attr in _BANNED_NAMES:
                    offenders.append(f"{py}:{node.lineno} (attr .{node.attr})")
                # `ctx.update(nav_items=...)` or `dict(nav_items=...)` (kwarg)
                if isinstance(node, ast.keyword) and node.arg == "nav_items":
                    offenders.append(f"{py}:{node.lineno} (kwarg nav_items=)")

            # Second pass: find subscripts or dict literals using "nav_items"
            for node in ast.walk(tree):
                if isinstance(node, ast.Subscript):
                    idx = node.slice
                    if isinstance(idx, ast.Constant) and idx.value == "nav_items":
                        offenders.append(f'{py}:{node.lineno} (subscript ["nav_items"])')
                if isinstance(node, ast.Dict):
                    for key in node.keys:
                        if isinstance(key, ast.Constant) and key.value == "nav_items":
                            offenders.append(f'{py}:{node.lineno} (dict key "nav_items")')

        # Template pass: flag any .html template that mentions `nav_items`.
        # Templates don't have docstrings to false-positive on.
        templates_root = root.parent / "templates"
        if not templates_root.exists():
            templates_root = root / "templates"  # fallback if structure differs
        for html in templates_root.rglob("*.html"):
            if "nav_items" in html.read_text():
                offenders.append(f"{html} (template references nav_items)")

        assert not offenders, (
            "Found references to nav_items / _BASE_NAV_ITEMS / NavItem / _nav_items "
            "in production code: " + ", ".join(offenders)
        )


class TestTournamentScopedNamespaceRegistration:
    """If a new league app is mounted under `/t/<slug>/`, its namespace
    must be added to `_TOURNAMENT_SCOPED_NAMESPACES` or the sidebar will
    silently lose its tournament-scoped context on that app's pages.
    This test derives the mounted namespaces at test time and fails
    loudly when the frozenset drifts out of sync."""

    def test_all_tournament_mounted_namespaces_are_registered(self):
        from django.urls import get_resolver

        from core.context_processors import _TOURNAMENT_SCOPED_NAMESPACES

        root = get_resolver()
        # Walk the top-level URL patterns and find any URLResolver
        # (i.e. `include(...)`) whose pattern's route prefix is
        # `t/<slug:slug>/`. Collect its `.app_name`.
        mounted_under_t: set[str] = set()
        for pattern in root.url_patterns:
            # URLResolver has `.pattern` (Pattern-like) and `.app_name`
            if not hasattr(pattern, "url_patterns"):
                continue  # URLPattern (leaf), not an include
            route = getattr(pattern.pattern, "_route", None) or str(pattern.pattern)
            if "t/<slug:slug>/" in route:
                app_name = pattern.app_name
                if app_name:
                    mounted_under_t.add(app_name)

        # Sanity: we found the known namespaces. If this assertion fails,
        # the resolver introspection approach needs adjusting.
        assert "tournament" in mounted_under_t, (
            f"Expected `tournament` app_name under /t/<slug>/; found: {sorted(mounted_under_t)}"
        )

        missing = mounted_under_t - _TOURNAMENT_SCOPED_NAMESPACES
        assert not missing, (
            f"New URL namespace(s) mounted under /t/<slug>/ without being "
            f"added to _TOURNAMENT_SCOPED_NAMESPACES: {sorted(missing)}. "
            f"Edit `core/context_processors.py` to register them."
        )
