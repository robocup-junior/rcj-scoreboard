"""Stage create / edit / delete views."""

import pytest
from django.urls import reverse

from core.models import Stage
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)
from soccer.tests.factories import SoccerStageConfigFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, league, stage=None, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    if stage is not None:
        kwargs["pk"] = stage.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


@pytest.mark.parametrize("name", ["stage_create", "stage_edit", "stage_delete"])
def test_host_only_pages(client_for, public_tournament, stage, name):
    url = _url(name, stage.league, None if name == "stage_create" else stage)
    assert_access(client_for, url, anon="login", viewer=403, editor=403, host=200)


def test_create_404s_for_a_league_of_another_tournament(host_client, tournament):
    LeagueFactory(abbrev="VIS")
    url = reverse("tournament:stage_create", kwargs={"slug": tournament.slug, "abbrev": "VIS"})
    assert host_client.get(url).status_code == 404


@pytest.mark.parametrize("name", ["stage_edit", "stage_delete"])
def test_stage_of_another_league_404s(host_client, league, name):
    foreign = StageFactory(league=LeagueFactory(tournament=league.tournament, abbrev="VIS"))
    assert host_client.get(_url(name, league, foreign)).status_code == 404


def test_create_writes_stage_and_soccer_config(host_client, league):
    response = host_client.post(
        _url("stage_create", league),
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 2},
    )
    assert response["Location"] == _url("league_detail", league)
    stage = Stage.objects.get(league=league)
    assert (stage.name, stage.stage_type, stage.league_app) == ("Groups", "round_robin", "soccer")
    assert (stage.status, stage.order) == (Stage.Status.DRAFT, 1)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.rr_legs, config.swiss_rounds, config.se_bracket_size) == (2, None, None)


def test_create_without_config_value_re_renders(host_client, league):
    url = _url("stage_create", league)
    response = host_client.post(url, {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN})
    assert response.status_code == 200
    assert not league.stages.exists()
    assert not SoccerStageConfig.objects.exists()


def test_create_appends_order(host_client, league):
    StageFactory(league=league, order=1)
    StageFactory(league=league, order=4)
    data = {"name": "Finals", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 4}
    host_client.post(_url("stage_create", league), data)
    assert league.stages.get(name="Finals").order == 5


def test_edit_changes_type_and_swaps_config(host_client, stage):
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    response = host_client.post(
        _url("stage_edit", stage.league, stage),
        {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 6},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert (stage.name, stage.stage_type) == ("Renamed", STAGE_TYPE_SWISS)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.rr_legs, config.swiss_rounds) == (None, 6)


def test_delete_page_names_the_stage(host_client, stage):
    assert b"Round 1" in host_client.get(_url("stage_delete", stage.league, stage)).content


def test_delete_removes_stage_and_config(host_client, stage):
    SoccerStageConfigFactory(stage=stage)
    response = host_client.post(_url("stage_delete", stage.league, stage))
    assert response["Location"] == _url("league_detail", stage.league)
    assert not Stage.objects.filter(pk=stage.pk).exists()
    assert not SoccerStageConfig.objects.exists()


def _add_entry(stage):
    StageEntryFactory(stage=stage)


def _open(stage):
    Stage.objects.filter(pk=stage.pk).update(status=Stage.Status.OPEN)


def _seed_another_stage(stage):
    dependent = StageFactory(league=stage.league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfig.objects.create(stage=dependent, se_bracket_size=2, seed_source_stage=stage)


@pytest.mark.parametrize(
    ("block", "message"),
    [(_add_entry, b"entered team"), (_open, b"not draft"), (_seed_another_stage, b"seed source")],
)
def test_delete_refusals(host_client, stage, block, message):
    block(stage)
    response = host_client.post(_url("stage_delete", stage.league, stage))
    assert response.status_code == 200
    assert Stage.objects.filter(pk=stage.pk).exists()
    assert message in response.content.lower()


def test_delete_rejects_http_delete(host_client, stage):
    _open(stage)
    _add_entry(stage)
    assert host_client.delete(_url("stage_delete", stage.league, stage)).status_code == 405
    assert Stage.objects.filter(pk=stage.pk).exists()
