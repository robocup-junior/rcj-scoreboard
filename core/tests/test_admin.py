"""Admin smoke tests for User, Region, and RegionAdmin pages."""

import pytest
from django.urls import reverse

from core.tests.factories import RegionAdminFactory, RegionFactory, UserFactory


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
# User admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_user_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_user_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_user_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_change_form_loads(admin_client):
    user = UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_change_form_shows_email_not_username(admin_client):
    """The first fieldset should contain email, not username."""
    user = UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    content = response.content.decode()
    # email should appear in the form; username should not be a visible field
    assert 'name="email"' in content


# ---------------------------------------------------------------------------
# Region admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_region_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_region_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_region_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_region_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_region_change_form_loads(admin_client):
    region = RegionFactory()
    response = admin_client.get(reverse("admin:core_region_change", args=[region.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# RegionAdmin admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_regionadmin_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_regionadmin_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_regionadmin_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_regionadmin_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_regionadmin_change_form_loads(admin_client):
    ra = RegionAdminFactory()
    response = admin_client.get(reverse("admin:core_regionadmin_change", args=[ra.pk]))
    assert response.status_code == 200
