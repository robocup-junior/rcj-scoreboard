"""Integration tests for the tournament CRUD views (#10)."""

import pytest
from django.test import Client

from core.tests.factories import (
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
        assert f"/t/{t.slug}/edit/".encode() in response.content
        assert f"/t/{t.slug}/delete/".encode() in response.content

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
