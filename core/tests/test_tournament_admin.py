"""Smoke tests for Tournament and TournamentMembership admin pages."""

import pytest
from django.urls import reverse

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
    response = admin_client.get(reverse("admin:core_tournament_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_tournament_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_tournament_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_tournament_change_form_loads(admin_client):
    t = TournamentFactory()
    response = admin_client.get(reverse("admin:core_tournament_change", args=[t.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# TournamentMembership admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_membership_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_tournamentmembership_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_membership_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_tournamentmembership_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_membership_change_form_loads(admin_client):
    tm = TournamentMembershipFactory()
    response = admin_client.get(reverse("admin:core_tournamentmembership_change", args=[tm.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Tournament admin — archive workflow
# ---------------------------------------------------------------------------


def _get_tournament_form_data(admin_client, tournament):
    """Fetch the admin change form and extract all field values.

    This avoids brittle hardcoded POST payloads that break when fields
    are added to the model — the form always reflects the current schema.
    """
    url = reverse("admin:core_tournament_change", args=[tournament.pk])
    response = admin_client.get(url)
    assert response.status_code == 200
    # Extract initial data from the form context
    form = response.context["adminform"].form
    data = {}
    for name, field in form.fields.items():
        value = form.initial.get(name, field.initial)
        if value is None:
            value = ""
        # BooleanFields: Django admin uses "on" when checked
        if hasattr(field, "widget") and hasattr(field.widget, "check_test"):
            data[name] = "on" if value else ""
        else:
            data[name] = str(value) if value != "" else ""
    return data


@pytest.mark.django_db
def test_archiving_tournament_via_admin_sets_archived_at(admin_client):
    """Toggling is_archived=True in admin auto-populates archived_at."""
    t = TournamentFactory()
    assert t.archived_at is None

    data = _get_tournament_form_data(admin_client, t)
    data["is_archived"] = "on"
    data["_save"] = "Save"

    url = reverse("admin:core_tournament_change", args=[t.pk])
    response = admin_client.post(url, data)
    assert response.status_code == 302  # redirect on success
    t.refresh_from_db()
    assert t.is_archived is True
    assert t.archived_at is not None


@pytest.mark.django_db
def test_unarchiving_tournament_via_admin_clears_archived_at(admin_client):
    """Toggling is_archived=False in admin clears archived_at."""
    from django.utils import timezone as tz

    t = TournamentFactory(is_archived=True, archived_at=tz.now())

    data = _get_tournament_form_data(admin_client, t)
    data["is_archived"] = ""  # unchecked
    data["_save"] = "Save"

    url = reverse("admin:core_tournament_change", args=[t.pk])
    response = admin_client.post(url, data)
    assert response.status_code == 302
    t.refresh_from_db()
    assert t.is_archived is False
    assert t.archived_at is None


@pytest.mark.django_db
def test_re_saving_archived_tournament_does_not_change_archived_at(admin_client):
    """Re-saving an already-archived tournament preserves the original timestamp."""
    from django.utils import timezone as tz

    original_ts = tz.now()
    t = TournamentFactory(is_archived=True, archived_at=original_ts)

    data = _get_tournament_form_data(admin_client, t)
    data["is_archived"] = "on"
    data["_save"] = "Save"

    url = reverse("admin:core_tournament_change", args=[t.pk])
    response = admin_client.post(url, data)
    assert response.status_code == 302
    t.refresh_from_db()
    assert t.is_archived is True
    # archived_at should remain the original timestamp, not be re-stamped
    assert t.archived_at == original_ts
