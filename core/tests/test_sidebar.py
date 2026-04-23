"""Tests for sidebar context processor and template rendering."""

import pytest
from django.test import RequestFactory

from core.context_processors import nav
from core.tests.factories import (
    RegionAdminFactory,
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
