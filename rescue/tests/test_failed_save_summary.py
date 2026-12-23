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
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.models import RescueRun
from rescue.tests.factories import (
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueRunFactory,
)
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.maze_map_editor_helpers import _document_post_data, maze_document
from rescue.tests.views_helpers import (
    _edit_version,
    _line_map_document,
    _map_editor_url,
    _maps_url,
    _member,
    _rescue_league,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _simulation_run,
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


def test_every_rescue_form_shows_the_not_saved_summary_and_returns_400_on_a_failed_save(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    line = _run_stage(tournament, league=league)
    maze = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=league)
    simulation = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )
    challenge = StageFactory(
        league=league,
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
    )
    team = TeamFactory(league=league, name="Alpha")

    _login(client, tournament)  # the host: the map editors and the stage form
    line_map = RescueMapFactory(stage=line, width=4, length=4)
    response = client.post(
        _map_editor_url(tournament, league, line, line_map),
        {
            "action": "save",
            "name": "",
            "live_victims": 0,
            "dead_victims": 0,
            "league_type": "standard",
            "definition_json": json.dumps(_line_map_document()),
        },
    )
    assert_not_saved(response, "id_name")
    maze_map = RescueMazeMapFactory(stage=maze, width=2, length=2)
    response = client.post(
        _map_editor_url(tournament, league, maze, maze_map),
        _document_post_data(maze_document(), name=""),
    )
    assert_not_saved(response, "id_name")
    response = client.post(
        _stage_create_url(tournament, league), {"name": "", "stage_type": RESCUE_STAGE_TYPE_LINE}
    )
    assert_not_saved(response, "id_name")

    _login(client, tournament, "rescue.committee")
    run = _simulation_run(simulation, status=RescueRun.Status.PENDING)
    response = client.post(
        _judge_url(tournament, league, simulation, run),
        {"score": "", "minutes": 1, "seconds": 0},
    )
    assert_not_saved(response, "id_score")
    response = client.post(_maps_url(tournament, league, line), {"name": ""})
    assert_not_saved(response, "id_name")
    assert "This field is required." in response.content.decode()
    run = RescueRunFactory(stage=line)
    version = _edit_version(client, tournament, line, run)
    response = client.post(
        _run_edit_url(tournament, league, line, run), _run_edit_data(run, version, status="bogus")
    )
    assert_not_saved(response, "id_status")
    response = client.post(
        reverse(
            "rescue:stage_technical_challenge",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": challenge.pk},
        ),
        {f"score_{team.id}": "-1"},
    )
    assert_not_saved(response, f"id_score_{team.id}")
    assert "Alpha</a>" in response.content.decode()
