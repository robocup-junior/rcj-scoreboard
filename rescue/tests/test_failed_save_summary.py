"""#257: rescue forms show the "Not saved" summary and return 400 on a failed save."""

import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.models import RescueRun
from rescue.tests import cms_maps
from rescue.tests.factories import (
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueRunFactory,
)
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.maze_map_editor_helpers import _document_post_data, maze_document
from rescue.tests.views_helpers import (
    _cms_map_definition,
    _edit_version,
    _map_editor_url,
    _maps_url,
    _member,
    _rescue_league,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _simulation_run,
    _simulation_stage,
    _staff,
    _stage_create_url,
)
from tests.helpers import assert_not_saved

pytestmark = pytest.mark.django_db


def _login(client, tournament, role=None):
    user = (
        _member(tournament, TournamentMembership.Role.HOST)
        if role is None
        else _staff(tournament, role)
    )
    client.force_login(user)


def test_line_map_editor_save(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, width=4, length=4)
    _login(client, tournament)
    definition = _cms_map_definition()
    response = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        {
            "action": "save",
            "name": "",
            "width": definition["width"],
            "length": definition["length"],
            "height": definition["height"],
            "duration_seconds": definition["duration"],
            "live_victims": 0,
            "dead_victims": 0,
            "definition_json": json.dumps(cms_maps.from_editor(definition, None)),
        },
    )
    assert_not_saved(response, "id_name")


def test_maze_map_editor_save(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    _login(client, tournament)
    response = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        _document_post_data(maze_document(), name=""),
    )
    assert_not_saved(response, "id_name")


def test_simulation_judge(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    _login(client, tournament, "rescue.committee")
    response = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": "", "minutes": 1, "seconds": 0},
    )
    assert_not_saved(response, "id_score")


def test_stage_create(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _login(client, tournament)
    response = client.post(
        _stage_create_url(tournament, league), {"name": "", "stage_type": RESCUE_STAGE_TYPE_LINE}
    )
    assert_not_saved(response, "id_name")


def test_map_list_create(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    _login(client, tournament, "rescue.committee")
    response = client.post(_maps_url(tournament, stage.league, stage), {"name": ""})
    assert_not_saved(response, "id_name")
    assert "This field is required." in response.content.decode()


def test_run_edit(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage)
    _login(client, tournament, "rescue.committee")
    version = _edit_version(client, tournament, stage, run)
    response = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, version, status="bogus"),
    )
    assert_not_saved(response, "id_status")


def test_technical_challenge_scores(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    stage = StageFactory(
        league=league,
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
    )
    team = TeamFactory(league=league, name="Alpha")
    _login(client, tournament, "rescue.committee")
    response = client.post(
        reverse(
            "rescue:stage_technical_challenge",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        ),
        {f"score_{team.id}": "-1"},
    )
    assert_not_saved(response, f"id_score_{team.id}")
    assert "Alpha</a>" in response.content.decode()
