"""Admin smoke tests for soccer model pages."""

import pytest
from django.contrib import admin
from django.urls import reverse

from core.tests.factories import StageFactory
from soccer.models import SoccerStageConfig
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


# ---------------------------------------------------------------------------
# stage readonly on change form — behaviour, not rendered HTML
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_is_readonly_on_change_but_editable_on_add():
    """The admin freezes ``stage`` post-creation so operators cannot
    swap the OneToOne target through the change form. Test the
    `get_readonly_fields` contract directly — rendered-HTML checks are
    brittle against template changes."""
    ma = admin.site._registry[SoccerStageConfig]
    cfg = SoccerStageConfigFactory()
    assert "stage" in ma.get_readonly_fields(request=None, obj=cfg)
    assert "stage" not in ma.get_readonly_fields(request=None, obj=None)


@pytest.mark.django_db
def test_change_form_post_cannot_swap_stage(admin_client):
    """POST layer check: even a crafted change-form submission cannot
    mutate the OneToOne target. Defence in depth — the ORM `save()`
    guard would catch it even if the admin form were bypassed, but
    testing both layers independently guards against regression on
    either."""
    cfg = SoccerStageConfigFactory()
    original_stage_id = cfg.stage_id
    # Another free stage the attacker might try to swap to.
    other_stage = StageFactory(stage_type="round_robin")
    url = reverse("admin:soccer_soccerstageconfig_change", args=[cfg.pk])
    response = admin_client.post(
        url,
        data={
            "stage": other_stage.pk,
            "rr_legs": cfg.rr_legs,
            "_save": "Save",
        },
    )
    # Either the admin redirects (200/302 depending on validation) or
    # re-renders — the important bit is that the stored stage_id didn't
    # change. 302 on a successful save, 200 on form re-render with
    # validation errors; both are acceptable.
    assert response.status_code in (200, 302)
    cfg.refresh_from_db()
    assert cfg.stage_id == original_stage_id


# ---------------------------------------------------------------------------
# autocomplete endpoints — stage + seed_source_stage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field_name", ["stage", "seed_source_stage"])
@pytest.mark.django_db
def test_admin_autocomplete_filters_by_term(admin_client, field_name):
    """Both Stage FKs use autocomplete; the endpoint must narrow by
    search term on either one."""
    match = StageFactory(name="Group Round")
    nomatch = StageFactory(name="Bracket Round")
    url = reverse("admin:autocomplete") + (
        f"?app_label=soccer&model_name=soccerstageconfig&field_name={field_name}&term=Group"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert match.pk in ids
    assert nomatch.pk not in ids


@pytest.mark.parametrize("field_name", ["stage", "seed_source_stage"])
@pytest.mark.django_db
def test_admin_autocomplete_excludes_non_soccer_stages(admin_client, field_name):
    """limit_choices_to={'league_app': 'soccer'} on both Stage FKs
    means the autocomplete endpoint never offers rescue-app or other
    non-soccer stages."""
    soccer_stage = StageFactory(name="Match A", league_app="soccer")
    rescue_stage = StageFactory(name="Match A", league_app="rescue")
    url = reverse("admin:autocomplete") + (
        f"?app_label=soccer&model_name=soccerstageconfig&field_name={field_name}&term=Match"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert soccer_stage.pk in ids
    assert rescue_stage.pk not in ids
