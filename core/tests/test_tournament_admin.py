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


# ---------------------------------------------------------------------------
# Tournament admin — archive workflow
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_archiving_tournament_via_admin_sets_archived_at(admin_client):
    """Toggling is_archived=True in admin auto-populates archived_at."""
    t = TournamentFactory()
    assert t.archived_at is None

    response = admin_client.post(
        f"/admin/core/tournament/{t.pk}/change/",
        {
            "name": t.name,
            "slug": t.slug,
            "region": t.region_id,
            "start_date": str(t.start_date),
            "end_date": str(t.end_date),
            "timezone": t.timezone,
            "is_public": "on" if t.is_public else "",
            "description": t.description,
            "points_win": t.points_win,
            "points_draw": t.points_draw,
            "points_loss": t.points_loss,
            "has_third_place_match": "on",
            "is_archived": "on",
            "external_ref": "{}",
            "_save": "Save",
        },
    )
    assert response.status_code == 302  # redirect on success
    t.refresh_from_db()
    assert t.is_archived is True
    assert t.archived_at is not None


@pytest.mark.django_db
def test_unarchiving_tournament_via_admin_clears_archived_at(admin_client):
    """Toggling is_archived=False in admin clears archived_at."""
    from django.utils import timezone as tz

    t = TournamentFactory(is_archived=True, archived_at=tz.now())

    response = admin_client.post(
        f"/admin/core/tournament/{t.pk}/change/",
        {
            "name": t.name,
            "slug": t.slug,
            "region": t.region_id,
            "start_date": str(t.start_date),
            "end_date": str(t.end_date),
            "timezone": t.timezone,
            "is_public": "on" if t.is_public else "",
            "description": t.description,
            "points_win": t.points_win,
            "points_draw": t.points_draw,
            "points_loss": t.points_loss,
            "has_third_place_match": "on",
            # is_archived NOT included = unchecked
            "external_ref": "{}",
            "_save": "Save",
        },
    )
    assert response.status_code == 302
    t.refresh_from_db()
    assert t.is_archived is False
    assert t.archived_at is None
