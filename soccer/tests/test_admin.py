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
def test_soccerstageconfig_change_form_makes_stage_readonly(admin_client):
    """``stage`` is the OneToOne target — allowing edits on the change
    form either collides with another config or strands the old one,
    so the admin freezes it post-creation via get_readonly_fields."""
    cfg = SoccerStageConfigFactory()
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_change", args=[cfg.pk]))
    assert response.status_code == 200
    content = response.content.decode()
    # Read-only rendering uses a div.readonly, not a <select>/<input>.
    # The dead-giveaway: no editable widget named "stage".
    assert 'name="stage"' not in content


@pytest.mark.django_db
def test_soccerstageconfig_admin_stage_autocomplete_filters_by_term(admin_client):
    """Proves the autocomplete endpoint actually narrows by the search
    term — a naïve misconfiguration that returned every stage would
    pass a weaker 'match present' check."""
    match = StageFactory(name="Group Round")
    nomatch = StageFactory(name="Bracket Round")
    url = reverse("admin:autocomplete") + (
        "?app_label=soccer&model_name=soccerstageconfig&field_name=stage&term=Group"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert match.pk in ids
    assert nomatch.pk not in ids


@pytest.mark.django_db
def test_soccerstageconfig_admin_stage_autocomplete_excludes_non_soccer(admin_client):
    """limit_choices_to={'league_app': 'soccer'} on the stage FK means
    the autocomplete endpoint never offers rescue-app or other non-
    soccer stages, regardless of search term."""
    soccer_stage = StageFactory(name="Match A", league_app="soccer")
    rescue_stage = StageFactory(name="Match A", league_app="rescue")
    url = reverse("admin:autocomplete") + (
        "?app_label=soccer&model_name=soccerstageconfig&field_name=stage&term=Match"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert soccer_stage.pk in ids
    assert rescue_stage.pk not in ids
