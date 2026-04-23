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
            kwargs = {"slug": "with-teams"}

        req.resolver_match = _M()
        ctx = nav(req)
        assert ctx["nav_tournament_team_count"] == 5

    @pytest.mark.django_db
    def test_query_count_bounded(self, django_assert_num_queries):
        """One query for leagues, one prefetch for stages, one for team
        count, one for membership role lookup, one for
        tournaments_visible_to, one for RegionAdmin exists(). Total
        observed: 6 queries — locked as upper bound against regressions."""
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
        with django_assert_num_queries(6):
            ctx = nav(req)
            # Force evaluation of any lazy structures
            list(ctx["nav_tournament_leagues"])
            for lg in ctx["nav_tournament_leagues"]:
                list(lg.nav_stages)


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
        """No more Referees/Schedule/Matches/Standings/Publish disabled rows."""
        user = UserFactory()
        tournament = TournamentFactory(slug="clean", is_public=True)
        TournamentMembershipFactory(user=user, tournament=tournament, role="host")
        client.force_login(user)
        resp = client.get(f"/t/{tournament.slug}/")
        html = resp.content.decode()
        aside_start = html.find('<aside class="sidebar"')
        aside_end = html.find("</aside>", aside_start)
        aside_html = html[aside_start:aside_end]
        for label in ("Referees", "Schedule", "Publish"):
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
