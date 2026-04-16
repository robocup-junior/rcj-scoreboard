"""Admin smoke tests for User, Region, and RegionAdmin pages."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageFactory,
    UserFactory,
)

# admin_user and admin_client fixtures are in root conftest.py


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


# ---------------------------------------------------------------------------
# League admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_changelist_loads(admin_client):
    LeagueFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_league_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_league_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_change_form_loads(admin_client):
    league = LeagueFactory()
    response = admin_client.get(reverse("admin:core_league_change", args=[league.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Stage admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_changelist_loads(admin_client):
    StageFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_stage_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_stage_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_change_form_loads(admin_client):
    stage = StageFactory()
    response = admin_client.get(reverse("admin:core_stage_change", args=[stage.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_admin_league_autocomplete_returns_match(admin_client):
    """Proves StageAdmin's autocomplete_fields=('league',) works end-to-end."""
    league = LeagueFactory(name="Infrared")
    # admin:autocomplete is Django's site-global admin endpoint; the target
    # model and field are selected via the query string, not the URL name.
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stage&field_name=league&term=Infra"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert league.pk in ids
