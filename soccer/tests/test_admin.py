"""Admin smoke tests for soccer model pages."""

import pytest
from django.urls import reverse

from core.tests.factories import StageFactory
from soccer.tests.factories import SoccerStageConfigFactory

# admin_user and admin_client fixtures come from root conftest.py


@pytest.mark.django_db
def test_soccerstageconfig_changelist_loads(admin_client):
    SoccerStageConfigFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_soccerstageconfig_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_soccerstageconfig_change_form_loads(admin_client):
    cfg = SoccerStageConfigFactory()
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_change", args=[cfg.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_soccerstageconfig_admin_stage_autocomplete_returns_match(admin_client):
    """Proves SoccerStageConfigAdmin's autocomplete_fields=('stage',) works
    against StageAdmin's search_fields configuration."""
    stage = StageFactory(name="Group Round")
    url = reverse("admin:autocomplete") + (
        "?app_label=soccer&model_name=soccerstageconfig&field_name=stage&term=Group"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert stage.pk in ids
