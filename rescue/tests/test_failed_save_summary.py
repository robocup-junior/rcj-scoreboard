"""#257: rescue forms show the "Not saved" summary and return 400 on a failed save."""

import io
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.forms import CabinetFileUploadForm
from rescue.models import CabinetFile, RescueRun
from rescue.tests.factories import (
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueReservationFactory,
    RescueReservationSlotFactory,
    RescueRunFactory,
)
from rescue.tests.test_judging_simulation import _judge_url, _simulation_run, _simulation_stage
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition, _editor_post_data
from rescue.tests.test_views import (
    _cms_map_definition,
    _edit_version,
    _map_editor_url,
    _maps_url,
    _member,
    _rescue_league,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _schedule_url,
    _staff,
    _stage_create_url,
)

pytestmark = pytest.mark.django_db


def _assert_not_saved(response, field_id):
    html = response.content.decode()
    assert response.status_code == 400
    assert "data-error-summary" in html
    assert "Not saved" in html
    if field_id:
        assert f'<a href="#{field_id}" class="alert-link">' in html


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
            "definition_json": json.dumps(definition),
        },
    )
    _assert_not_saved(response, "id_name")


def test_maze_map_editor_save(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    _login(client, tournament)
    response = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        _editor_post_data(_cms_maze_map_definition(), name=""),
    )
    _assert_not_saved(response, "id_name")


def test_schedule_generator(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    _login(client, tournament, "rescue.committee")
    response = client.post(_schedule_url(tournament, stage.league, stage), {"action": "generate"})
    _assert_not_saved(response, "id_teams")


def test_schedule_csv_import(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    _login(client, tournament, "rescue.committee")
    upload = io.BytesIO(b"Round,Team\nR1,TeamA\n")
    upload.name = "bad.csv"
    response = client.post(
        _schedule_url(tournament, stage.league, stage), {"action": "import_csv", "file": upload}
    )
    _assert_not_saved(response, "id_file")


def test_simulation_judge(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    _login(client, tournament, "rescue.committee")
    response = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": "", "minutes": 1, "seconds": 0},
    )
    _assert_not_saved(response, "id_score")


def test_survey_list_create(client):
    tournament = TournamentFactory(is_public=False)
    _login(client, tournament)
    response = client.post(
        reverse("rescue:survey_list", kwargs={"slug": tournament.slug}), {"name": ""}
    )
    _assert_not_saved(response, "id_name")


def test_stage_create(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _login(client, tournament)
    response = client.post(
        _stage_create_url(tournament, league), {"name": "", "stage_type": RESCUE_STAGE_TYPE_LINE}
    )
    _assert_not_saved(response, "id_name")


def test_map_list_create(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    _login(client, tournament, "rescue.committee")
    response = client.post(_maps_url(tournament, stage.league, stage), {"name": ""})
    _assert_not_saved(response, "id_name")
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
    _assert_not_saved(response, "id_status")


def test_reservation_builder(client):
    tournament = TournamentFactory(is_public=False)
    reservation = RescueReservationFactory(tournament=tournament)
    _login(client, tournament)
    response = client.post(
        reverse("rescue:reservation_edit", kwargs={"slug": tournament.slug, "pk": reservation.pk}),
        {"name": "", "description": "", "enabled": "on", "deadline": "2026-06-01T10:00"},
    )
    _assert_not_saved(response, "id_name")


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
    _assert_not_saved(response, f"id_score_{team.id}")
    assert "Alpha</a>" in response.content.decode()


@pytest.mark.parametrize("url_name", ["rescue:rounds", "rescue:fields"])
def test_round_and_field_create(client, url_name):
    tournament = TournamentFactory(is_public=False)
    _login(client, tournament)
    response = client.post(reverse(url_name, kwargs={"slug": tournament.slug}), {"name": ""})
    _assert_not_saved(response, "id_name")


def test_reservation_list_create(client):
    tournament = TournamentFactory(is_public=False)
    _login(client, tournament)
    response = client.post(
        reverse("rescue:reservation_list", kwargs={"slug": tournament.slug}), {"name": ""}
    )
    _assert_not_saved(response, "id_name")


def _slots_url(tournament, reservation):
    return reverse(
        "rescue:reservation_slots", kwargs={"slug": tournament.slug, "pk": reservation.pk}
    )


def test_reservation_slot_create(client):
    tournament = TournamentFactory(is_public=False)
    reservation = RescueReservationFactory(tournament=tournament)
    _login(client, tournament)
    response = client.post(
        _slots_url(tournament, reservation),
        {"start": "", "duration_minutes": 15, "capacity": 1},
    )
    _assert_not_saved(response, "id_start")


def test_reservation_slot_edit(client):
    tournament = TournamentFactory(is_public=False)
    reservation = RescueReservationFactory(tournament=tournament)
    slot = RescueReservationSlotFactory(reservation=reservation)
    _login(client, tournament)
    response = client.post(
        _slots_url(tournament, reservation),
        {"slot_pk": slot.pk, "start": "", "duration_minutes": 15, "capacity": 1},
    )
    # The edit row has its own ids, so the link lands on it, not the add form.
    _assert_not_saved(response, "id_edit_start")
    assert 'id="id_edit_start"' in response.content.decode()


def test_team_document_row(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    TeamFactory(league=league, name="Alpha")
    team = TeamFactory(league=league, name="Beta")
    _login(client, tournament)
    response = client.post(
        reverse("rescue:document_config_teams", kwargs={"slug": tournament.slug}),
        {"team_pk": team.pk, "penalty_percent": "abc"},
    )
    field_id = f"id_team{team.pk}_penalty_percent"
    _assert_not_saved(response, field_id)
    html = response.content.decode()
    assert f'id="{field_id}"' in html
    assert "Beta \u00b7 Penalty" in html


def test_cabinet_upload(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(CabinetFileUploadForm, "MAX_FILE_BYTES", 5)
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _login(client, tournament)
    response = client.post(
        reverse("rescue:cabinet_league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}),
        {"file": SimpleUploadedFile("big.txt", b"hello world", content_type="text/plain")},
    )
    _assert_not_saved(response, "id_file")
    assert "too large" in response.content.decode()
    assert not CabinetFile.objects.exists()
