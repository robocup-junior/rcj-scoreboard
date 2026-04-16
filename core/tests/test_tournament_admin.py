"""Smoke tests for Tournament and TournamentMembership admin pages."""

import pytest

from core.tests.factories import TournamentFactory, TournamentMembershipFactory


@pytest.fixture
def admin_user(db):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_superuser(email="admin@example.test", password="testpass")


@pytest.fixture
def admin_client(client, admin_user):
    client.force_login(admin_user)
    return client


# ---------------------------------------------------------------------------
# Tournament admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_changelist_loads(admin_client):
    response = admin_client.get("/admin/core/tournament/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_tournament_add_form_loads(admin_client):
    response = admin_client.get("/admin/core/tournament/add/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_tournament_change_form_loads(admin_client):
    t = TournamentFactory()
    response = admin_client.get(f"/admin/core/tournament/{t.pk}/change/")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# TournamentMembership admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_membership_changelist_loads(admin_client):
    response = admin_client.get("/admin/core/tournamentmembership/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_membership_add_form_loads(admin_client):
    response = admin_client.get("/admin/core/tournamentmembership/add/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_membership_change_form_loads(admin_client):
    tm = TournamentMembershipFactory()
    response = admin_client.get(f"/admin/core/tournamentmembership/{tm.pk}/change/")
    assert response.status_code == 200
