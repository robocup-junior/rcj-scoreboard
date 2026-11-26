"""Regression tests for the scoreboard-native Rescue app."""

import io
import json
from datetime import date, time
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.mixins import role_denied_message
from core.models import Field, League, StaffGrant, Stage, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.forms import RescueMapImportForm, RescueMazeMapImportForm
from rescue.models import RescueMap, RescueRound, RescueRun
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.views import _SESSION_PREVIEW_KEY

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _landing_url(tournament):
    return reverse("rescue:landing", kwargs={"slug": tournament.slug})


def _stage_url(tournament, league, stage):
    return reverse(
        "rescue:stage",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _stage_create_url(tournament, league):
    return reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _maps_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _map_editor_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_editor",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_export_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_export",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_import_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_import",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _schedule_url(tournament, league, stage):
    return reverse(
        "rescue:stage_schedule",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _runs_url(tournament, league, stage):
    return reverse(
        "rescue:stage_runs",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _run_edit_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _rounds_url(tournament):
    return reverse("rescue:rounds", kwargs={"slug": tournament.slug})


def _fields_url(tournament):
    return reverse("tournament:locations", kwargs={"slug": tournament.slug})


def _member(tournament, role):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    return user


def _staff(tournament, role):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    return user


def _rescue_league(tournament, **overrides):
    data = {
        "tournament": tournament,
        "league_type": League.Type.RESCUE,
        "abbrev": "RSC",
    }
    data.update(overrides)
    return LeagueFactory(**data)


def _run_stage(tournament=None, stage_type=RESCUE_STAGE_TYPE_LINE, **overrides):
    league = overrides.pop("league", None) or _rescue_league(tournament or TournamentFactory())
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type, **overrides
    )


# ---------------------------------------------------------------------------
# Landing dashboard
# ---------------------------------------------------------------------------


def test_landing_lists_the_leagues_with_their_stage_pages(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament, abbrev="LIN", name="Line")
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_landing_url(tournament))

    assert resp.status_code == 200
    assert "LIN" in resp.content.decode()
    stage_page = reverse(
        "rescue:stage", kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    )
    assert stage_page.encode() in resp.content


@pytest.mark.parametrize("host", [True, False], ids=["host", "visitor"])
def test_landing_offers_new_league_to_league_managers_only(client, host):
    tournament = TournamentFactory(is_public=True)
    if host:
        client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    create = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    assert (create in client.get(_landing_url(tournament)).content.decode()) is host


# ---------------------------------------------------------------------------
# Rounds / Fields CRUD (tournament-scoped)
# ---------------------------------------------------------------------------


def test_host_can_add_and_delete_round(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_rounds_url(tournament), {"name": "R1"})
    assert resp.status_code in (302, 303)
    round_ = RescueRound.objects.get(tournament=tournament, name="R1")

    resp = client.post(
        reverse("rescue:round_delete", kwargs={"slug": tournament.slug, "pk": round_.pk})
    )
    assert resp.status_code in (302, 303)
    assert not RescueRound.objects.filter(pk=round_.pk).exists()


def test_round_name_unique_per_tournament_surfaces_form_error(client):
    tournament = TournamentFactory(is_public=False)
    RescueRoundFactory(tournament=tournament, name="R1")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_rounds_url(tournament), {"name": "R1"})
    assert resp.status_code == 400
    assert RescueRound.objects.filter(tournament=tournament, name="R1").count() == 1


def test_host_can_add_and_delete_field(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {"group": "rescue", "table_type": "line", "prefix": "F", "count": "1"},
    )
    assert resp.status_code in (302, 303)
    field = Field.objects.get(tournament=tournament, name="F 1", group="rescue")

    resp = client.post(_fields_url(tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert not Field.objects.filter(pk=field.pk).exists()


def test_rounds_and_fields_shared_across_leagues(client):
    """A round/field created once is visible from every league's schedule
    generator in the same tournament (source CMS parity)."""
    tournament = TournamentFactory(is_public=False)
    RescueRoundFactory(tournament=tournament, name="R1")
    RescueFieldFactory(tournament=tournament, name="F1")
    line_stage = _run_stage(
        tournament, RESCUE_STAGE_TYPE_LINE, league=_rescue_league(tournament, abbrev="LIN")
    )
    maze_stage = _run_stage(
        tournament, RESCUE_STAGE_TYPE_MAZE, league=_rescue_league(tournament, abbrev="MAZ")
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    for stage, league in [(line_stage, line_stage.league), (maze_stage, maze_stage.league)]:
        resp = client.get(_schedule_url(tournament, league, stage))
        html = resp.content.decode()
        assert "R1" in html
        assert "F1" in html


# ---------------------------------------------------------------------------
# Stage hub
# ---------------------------------------------------------------------------


def test_stage_hub_links_to_maps_schedule_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_stage_url(tournament, stage.league, stage))
    html = resp.content.decode()
    assert resp.status_code == 200
    assert _maps_url(tournament, stage.league, stage).encode() in resp.content
    assert _schedule_url(tournament, stage.league, stage).encode() in resp.content
    assert _runs_url(tournament, stage.league, stage).encode() in resp.content
    assert "Run monitor" not in html  # old cluttered-list copy must be gone


def test_stage_hub_non_run_stage_has_no_maps_schedule_runs_links(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type="technical_challenge"
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_stage_url(tournament, league, stage))
    assert resp.status_code == 200
    assert _maps_url(tournament, league, stage).encode() not in resp.content


# ---------------------------------------------------------------------------
# Maps list + create (bound to editor) + delete
# ---------------------------------------------------------------------------


def test_maps_list_shows_existing_maps(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage, name="M1-1")
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_maps_url(tournament, stage.league, stage))
    assert b"M1-1" in resp.content


def test_create_map_redirects_straight_into_editor(client):
    """Map creation is bound to the editor: there is no separate map form."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_maps_url(tournament, stage.league, stage), {"name": "New Map"})
    assert resp.status_code in (302, 303)
    map_ = RescueMap.objects.get(stage=stage, name="New Map")
    assert resp["Location"] == _map_editor_url(tournament, stage.league, stage, map_)


def test_map_delete_removes_row(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    url = reverse(
        "rescue:stage_map_delete",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )
    resp = client.post(url)
    assert resp.status_code in (302, 303)
    assert not RescueMap.objects.filter(pk=map_.pk).exists()


def test_map_delete_keeps_row_when_related_run_has_started(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    original_definition = {
        "width": 4,
        "length": 5,
        "tiles": {"0,0,0": {"rot": 90, "tileType": {"_id": "straight"}}},
    }
    map_ = RescueMapFactory(
        stage=stage,
        name="Locked Map",
        width=4,
        length=5,
        definition=original_definition,
    )
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.RUNNING)
    client.force_login(_staff(tournament, "rescue.committee"))

    url = reverse(
        "rescue:stage_map_delete",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )
    resp = client.post(url)

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _maps_url(tournament, stage.league, stage)
    assert any("cannot be deleted" in str(message) for message in get_messages(resp.wsgi_request))
    map_.refresh_from_db()
    assert map_.name == "Locked Map"
    assert map_.width == 4
    assert map_.length == 5
    assert map_.definition == original_definition


def test_public_anonymous_cannot_create_map(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    resp = client.post(_maps_url(tournament, stage.league, stage), {"name": "Sneaky"})
    assert resp.status_code == 302
    assert not RescueMap.objects.filter(stage=stage, name="Sneaky").exists()


# ---------------------------------------------------------------------------
# Map editor: save grid, export, import
# ---------------------------------------------------------------------------


def _cms_map_definition(**overrides):
    definition = {
        "tileSet": "line-2026",
        "name": "CMS Final",
        "width": 5,
        "length": 6,
        "height": 2,
        "duration": 300,
        "finished": True,
        "startTile": {"x": 0, "y": 0, "z": 0},
        "startTile2": {"x": 1, "y": 0, "z": 1},
        "tiles": {
            "0,0,0": {
                "x": 0,
                "y": 0,
                "z": 0,
                "rot": 90,
                "tileType": {
                    "_id": "straight",
                    "image": "straight.png",
                    "gaps": False,
                    "intersections": 0,
                    "seesaw": False,
                    "paths": [[0, 2]],
                },
                "items": {"obstacles": 1, "speedbumps": 0, "rampPoints": 2},
                "checkPoint": True,
                "levelUp": False,
                "levelDown": False,
                "index": [0],
                "next": ["1,0,0"],
                "evacEntrance": False,
                "evacExit": False,
            },
            "1,0,1": {
                "x": 1,
                "y": 0,
                "z": 1,
                "rot": 180,
                "tileType": {
                    "_id": "corner",
                    "image": "corner.png",
                    "gaps": True,
                    "intersections": 1,
                    "seesaw": False,
                    "paths": [[1, 2]],
                },
                "items": {"obstacles": 0, "speedbumps": 1, "rampPoints": 0},
                "checkPoint": False,
                "levelUp": True,
                "levelDown": False,
                "index": [1, 2],
                "next": [],
                "evacEntrance": True,
                "evacExit": True,
            },
        },
        "victims": {"live": 3, "dead": 2},
        "indexCount": 7,
        "EvacuationAreaLoPIndex": 4,
    }
    definition.update(overrides)
    return definition


def test_map_editor_get_renders_existing_cells(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(
        stage=stage,
        definition={"width": 4, "length": 4, "cells": {"0,0": {"tile": "straight", "rot": 0}}},
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_editor_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert b"straight" in resp.content


def test_map_editor_post_persists_cms_definition_columns_and_tiles(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, width=4, length=4)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_map_definition()
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        {
            "name": definition["name"],
            "width": definition["width"],
            "length": definition["length"],
            "height": definition["height"],
            "duration_seconds": definition["duration"],
            "is_finished": "on",
            "live_victims": definition["victims"]["live"],
            "dead_victims": definition["victims"]["dead"],
            "definition_json": json.dumps(definition),
        },
    )
    assert resp.status_code in (302, 303)

    map_.refresh_from_db()
    assert map_.name == "CMS Final"
    assert map_.width == 5
    assert map_.length == 6
    assert map_.height == 2
    assert map_.duration_seconds == 300
    assert map_.is_finished is True
    assert map_.live_victims == 3
    assert map_.dead_victims == 2
    assert map_.definition["startTile"] == {"x": 0, "y": 0, "z": 0}
    assert map_.definition["startTile2"] == {"x": 1, "y": 0, "z": 1}
    assert map_.definition["tiles"]["0,0,0"]["rot"] == 90
    assert map_.definition["tiles"]["1,0,1"]["tileType"]["image"] == "corner.png"
    assert map_.definition["tiles"]["1,0,1"]["items"]["speedbumps"] == 1
    assert "cells" not in map_.definition


@pytest.mark.parametrize(
    "locked_status",
    [
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
    ],
    ids=["running", "scored", "signed"],
)
def test_map_editor_post_keeps_cms_definition_when_related_run_is_locked(client, locked_status):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    original_definition = _cms_map_definition(
        name="Locked Original",
        width=4,
        length=4,
        height=1,
        duration=240,
        finished=False,
        victims={"live": 1, "dead": 0},
        indexCount=2,
    )
    map_ = RescueMapFactory(
        stage=stage,
        name="Locked Original",
        width=4,
        length=4,
        height=1,
        duration_seconds=240,
        is_finished=False,
        live_victims=1,
        dead_victims=0,
        definition=original_definition,
    )
    RescueRunFactory(stage=stage, map=map_, status=locked_status)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    replacement_definition = _cms_map_definition(
        name="Mutated CMS Final",
        width=8,
        length=9,
        height=3,
        duration=120,
        finished=True,
        victims={"live": 7, "dead": 6},
        indexCount=99,
    )
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        {
            "name": replacement_definition["name"],
            "width": replacement_definition["width"],
            "length": replacement_definition["length"],
            "height": replacement_definition["height"],
            "duration_seconds": replacement_definition["duration"],
            "is_finished": "on",
            "live_victims": replacement_definition["victims"]["live"],
            "dead_victims": replacement_definition["victims"]["dead"],
            "definition_json": json.dumps(replacement_definition),
        },
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _map_editor_url(tournament, stage.league, stage, map_)
    assert any("cannot be edited" in str(message) for message in get_messages(resp.wsgi_request))
    map_.refresh_from_db()
    assert map_.name == "Locked Original"
    assert map_.width == 4
    assert map_.length == 4
    assert map_.height == 1
    assert map_.duration_seconds == 240
    assert map_.is_finished is False
    assert map_.live_victims == 1
    assert map_.dead_victims == 0
    assert map_.definition == original_definition


def test_map_export_filename_survives_quotes_line_breaks_and_accents(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name='Žilina "A"\r\nX-Evil: 1', is_finished=True)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert resp["Content-Disposition"] == (
        "attachment; filename*=utf-8''%C5%BDilina%20%22A%22%0D%0AX-Evil%3A%201.json"
    )


def test_map_export_returns_full_cms_definition(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    definition = _cms_map_definition()
    map_ = RescueMapFactory(
        stage=stage,
        name="CMS Final",
        width=5,
        length=6,
        duration_seconds=300,
        is_finished=True,
        definition=definition,
    )
    for attr, value in (("height", 2), ("live_victims", 3), ("dead_victims", 2)):
        if hasattr(map_, attr):
            setattr(map_, attr, value)
    map_.save()
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/json"

    payload = json.loads(resp.content)
    assert payload["tileSet"] == "line-2026"
    assert payload["name"] == "CMS Final"
    assert payload["width"] == 5
    assert payload["length"] == 6
    assert payload["height"] == 2
    assert payload["duration"] == 300
    assert payload["finished"] is True
    assert payload["startTile"] == {"x": 0, "y": 0, "z": 0}
    assert payload["startTile2"] == {"x": 1, "y": 0, "z": 1}
    assert payload["victims"] == {"live": 3, "dead": 2}
    assert payload["indexCount"] == 7
    assert payload["EvacuationAreaLoPIndex"] == 4
    assert payload["tiles"]["0,0,0"]["tileType"]["paths"] == [[0, 2]]
    assert payload["tiles"]["1,0,1"]["levelUp"] is True
    assert "cells" not in payload
    assert "duration_seconds" not in payload


def test_map_import_accepts_cms_definition_and_updates_columns(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name="Old Map", width=4, length=4)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps(_cms_map_definition()).encode())
    upload.name = "cms-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)

    map_.refresh_from_db()
    entry = LogEntry.objects.get_for_object(map_).latest("pk")
    assert (entry.additional_data["source"], entry.additional_data["import"]) == (
        "import",
        "rescue_map_json",
    )
    assert map_.name == "CMS Final"
    assert map_.width == 5
    assert map_.length == 6
    assert map_.height == 2
    assert map_.duration_seconds == 300
    assert map_.is_finished is True
    assert map_.live_victims == 3
    assert map_.dead_victims == 2
    assert map_.definition["tileSet"] == "line-2026"
    assert map_.definition["startTile2"] == {"x": 1, "y": 0, "z": 1}
    assert map_.definition["victims"] == {"live": 3, "dead": 2}
    assert map_.definition["tiles"]["1,0,1"]["evacExit"] is True
    assert map_.definition["tiles"]["0,0,0"]["items"]["rampPoints"] == 2


def test_map_import_accepts_legacy_cells_and_converts_to_tiles(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, width=4, length=4)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    legacy_definition = {
        "width": 3,
        "length": 2,
        "cells": {
            "0,0": {"tile": "start", "rot": 0},
            "2,1": {"tile": "corner", "rot": 270},
        },
    }
    upload = io.BytesIO(json.dumps(legacy_definition).encode())
    upload.name = "legacy-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)

    map_.refresh_from_db()
    assert map_.width == 3
    assert map_.length == 2
    assert "cells" not in map_.definition
    start_tile = map_.definition["tiles"]["0,0,0"]
    assert start_tile["x"] == 0
    assert start_tile["y"] == 0
    assert start_tile["z"] == 0
    assert start_tile["rot"] == 0
    assert start_tile["tileType"]["image"] == "start"
    corner_tile = map_.definition["tiles"]["2,1,0"]
    assert corner_tile["x"] == 2
    assert corner_tile["y"] == 1
    assert corner_tile["z"] == 0
    assert corner_tile["rot"] == 270
    assert corner_tile["tileType"]["image"] == "corner"


def test_map_import_deduplicates_name_colliding_with_another_map(client):
    """Importing a JSON export whose ``name`` collides with a *different*
    map in the same stage must not crash with an IntegrityError -- it
    should rename the imported map instead (mirrors the existing
    ``_unique_map_name`` behavior already used by "Duplicate")."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage, name="New Map")
    target = RescueMapFactory(stage=stage, name="Blank")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps(_cms_map_definition(name="New Map")).encode())
    upload.name = "cms-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, target), {"file": upload})
    assert resp.status_code in (302, 303)

    target.refresh_from_db()
    assert target.name != "New Map"
    assert target.name.startswith("New Map")
    assert RescueMap.objects.filter(stage=stage, name="New Map").count() == 1


# ---------------------------------------------------------------------------
# Schedule generator: form validation, preview, execute
# ---------------------------------------------------------------------------


def _seed_schedule_inputs(tournament, stage, n_teams=4, n_rounds=4, n_fields=2, n_maps=4):
    teams = [TeamFactory(league=stage.league, name=f"Team{i}") for i in range(n_teams)]
    rounds = [RescueRoundFactory(tournament=tournament, name=f"R{i}") for i in range(n_rounds)]
    fields = [RescueFieldFactory(tournament=tournament, name=f"F{i}") for i in range(n_fields)]
    maps = [RescueMapFactory(stage=stage, name=f"M{i}") for i in range(n_maps)]
    return teams, rounds, fields, maps


def test_generator_preview_then_execute_creates_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(tournament, stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0  # not committed yet

    resp = client.get(_schedule_url(tournament, stage.league, stage))
    assert b"Preview" in resp.content

    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 16


@pytest.mark.parametrize("tz_name", ["Europe/Berlin", "America/Los_Angeles"])
def test_generator_interprets_start_time_in_tournament_timezone(client, tz_name):
    # Regression for #252: the entered start time was read as UTC, so a
    # Berlin "09:00" was stored as 09:00 UTC (11:00 local).
    tournament = TournamentFactory(is_public=False, timezone=tz_name)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=1, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)

    resp = client.post(
        url,
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2027-04-03T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code in (302, 303)
    resp = client.post(url, {"action": "execute"})
    assert resp.status_code in (302, 303)

    tz = ZoneInfo(tz_name)
    by_date = {}
    for start in RescueRun.objects.filter(stage=stage).values_list("start_time", flat=True):
        local = start.astimezone(tz)
        by_date.setdefault(local.date(), []).append(local.time())
    assert {d: min(times) for d, times in by_date.items()} == {
        date(2027, 4, 3): time(9, 0),
        date(2027, 4, 4): time(10, 0),
    }


def test_generator_shows_tournament_timezone_for_start_time(client):
    tournament = TournamentFactory(is_public=False, timezone="Europe/Berlin")
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))
    resp = client.get(_schedule_url(tournament, stage.league, stage))
    assert "Time zone: Europe/Berlin." in resp.content.decode()


def test_generator_rejects_mismatched_rounds_and_maps(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(tournament, stage, n_rounds=4, n_maps=2)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code == 400
    assert b"must match" in resp.content
    assert RescueRun.objects.filter(stage=stage).count() == 0


def test_execute_without_preview_shows_error(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage), {"action": "execute"}, follow=True
    )
    assert b"Nothing to execute" in resp.content


def test_csv_import_preview_then_execute(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="Team0")
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    map_ = RescueMapFactory(stage=stage, name="M1")
    client.force_login(_staff(tournament, "rescue.committee"))

    csv_content = (
        "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
        f"{round_.name},{team.name},{map_.name},{field.name},2026-07-17T09:00,1\n"
    ).encode()
    upload = io.BytesIO(csv_content)
    upload.name = "schedule.csv"

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code in (302, 303)

    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})
    assert resp.status_code in (302, 303)
    run = RescueRun.objects.get(stage=stage)
    assert run.team == team
    assert run.round == round_
    assert run.field == field
    assert run.map == map_
    data = LogEntry.objects.get_for_object(run).get().additional_data
    assert (data["source"], data["import"]) == ("import", "rescue_csv")
    assert data["involves"] == {"league_ids": [stage.league_id], "team_ids": [team.pk]}


def test_csv_import_rejects_missing_columns(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    upload = io.BytesIO(b"Round,Team\nR1,TeamA\n")
    upload.name = "bad.csv"
    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code == 400
    assert b"must have columns" in resp.content


def test_csv_import_with_nul_is_file_error_and_stashes_nothing(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    upload = io.BytesIO(
        b"Round,Team,Map,Field,StartTime,NormalizationGroupId\nR1,Team\x000,M1,F1,2026-07-17T09:00,1\n"
    )
    upload.name = "schedule.csv"
    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code == 400
    assert b"NUL" in resp.content
    assert f"{_SESSION_PREVIEW_KEY}:{stage.pk}" not in client.session
    assert RescueRun.objects.filter(stage=stage).count() == 0


@pytest.mark.parametrize(
    "raw", [b'{"tiles": {}, "name": "a\x00b"}', b'{"tiles": {}, "name": "a\\u0000b"}']
)
def test_map_import_with_nul_is_refused_and_map_unchanged(client, raw):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name="Old Map", width=4, length=4)
    definition = map_.definition
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(raw)
    upload.name = "map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name == "Old Map"
    assert map_.definition == definition


@pytest.mark.parametrize("form_class", [RescueMapImportForm, RescueMazeMapImportForm])
@pytest.mark.parametrize(
    "raw",
    [
        b'{"cells": {}, "tiles": {}, "name": "a\x00b"}',
        b'{"cells": {}, "tiles": {}, "name": "a\\u0000b"}',
    ],
)
def test_map_import_forms_report_nul_as_file_error(raw, form_class):
    upload = SimpleUploadedFile("map.json", raw)
    form = form_class({}, {"file": upload})
    assert not form.is_valid()
    assert "NUL" in form.errors["file"][0]
    assert "Excel" not in form.errors["file"][0]


def test_public_anonymous_cannot_generate_schedule(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "generate"})
    assert resp.status_code == 302


# ---------------------------------------------------------------------------
# Run overview: filters, bulk delete, edit
# ---------------------------------------------------------------------------


def test_run_overview_filters_by_round_field_team(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    round_a = RescueRoundFactory(tournament=tournament, name="R1")
    round_b = RescueRoundFactory(tournament=tournament, name="R2")
    team_a = TeamFactory(league=stage.league, name="Alpha")
    team_b = TeamFactory(league=stage.league, name="Beta")
    RescueRunFactory(stage=stage, round=round_a, team=team_a)
    RescueRunFactory(stage=stage, round=round_b, team=team_b)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_runs_url(tournament, stage.league, stage), {"round": "R1"})
    html = resp.content.decode()
    assert "Alpha" in html
    assert "Beta" not in html

    resp = client.get(_runs_url(tournament, stage.league, stage), {"team": "Bet"})
    html = resp.content.decode()
    assert "Beta" in html
    assert "Alpha" not in html


def test_run_overview_paginates(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    for _ in range(55):
        RescueRunFactory(stage=stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_runs_url(tournament, stage.league, stage))
    assert resp.context["page"].paginator.num_pages == 2
    assert len(resp.context["runs"]) == 50


def test_run_overview_bulk_delete(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run_a = RescueRunFactory(stage=stage)
    run_b = RescueRunFactory(stage=stage)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run_a.pk, run_b.pk]})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0


@pytest.mark.parametrize("role", ["rescue.committee", TournamentMembership.Role.HOST])
def test_run_overview_bulk_delete_skips_played_runs_and_reports_them(client, role):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    runs = {status: RescueRunFactory(stage=stage, status=status) for status in RescueRun.Status}
    user = _staff(tournament, role) if role == "rescue.committee" else _member(tournament, role)
    client.force_login(user)

    resp = client.post(
        _runs_url(tournament, stage.league, stage),
        {"run_id": [run.pk for run in runs.values()]},
    )

    assert resp.status_code in (302, 303)
    remaining = set(RescueRun.objects.filter(stage=stage).values_list("status", flat=True))
    assert remaining == {
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
    }
    texts = [str(m) for m in get_messages(resp.wsgi_request)]
    assert "Deleted 3 run(s)." in texts
    assert any(text.startswith("Skipped 3 played run(s)") for text in texts)


def test_run_overview_offers_delete_checkbox_only_for_unplayed_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    pending = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    cancelled = RescueRunFactory(stage=stage, status=RescueRun.Status.CANCELLED)
    scored = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED)
    signed = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED)
    client.force_login(_staff(tournament, "rescue.committee"))

    html = client.get(_runs_url(tournament, stage.league, stage)).content.decode()

    assert f'name="run_id" value="{pending.pk}"' in html
    assert f'name="run_id" value="{cancelled.pk}"' in html
    assert f'name="run_id" value="{scored.pk}"' not in html
    assert f'name="run_id" value="{signed.pk}"' not in html


def _edit_version(client, tournament, stage, run):
    """The version token the edit page hands out, as a browser would submit it."""
    resp = client.get(_run_edit_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    return resp.context["run_version"]


def _run_edit_data(run, version, **overrides):
    data = {
        "field": run.field_id,
        "map": run.map_id,
        "status": run.status,
        "score": run.score,
        "time_seconds": run.time_seconds,
        "adjustment": run.adjustment,
        "normalization_group": "",
        "comment": "",
        "version": version,
    }
    data.update(overrides)
    return data


def test_run_edit_updates_fields(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, adjustment=0, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(
            run,
            version,
            status=RescueRun.Status.SCORED,
            score=42,
            time_seconds=90,
            adjustment=-5,
        ),
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED
    assert run.score == 42
    assert run.adjustment == -5


def test_run_edit_rejects_form_opened_before_the_run_was_scored(client):
    """A host who opened the form before a judge scored the run must not
    save READY/0 over the judge's result."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.READY)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    stale_version = _edit_version(client, tournament, stage, run)

    judged = RescueRun.objects.get(pk=run.pk)
    judged.status = RescueRun.Status.SCORED
    judged.score = 120
    judged.save()

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, stale_version, status=RescueRun.Status.READY, score=0),
    )

    assert resp.status_code == 409
    assert any("changed after you opened the form" in m for m in _error_messages(resp))
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)
    # The re-rendered form carries the current values and version, so a
    # deliberate second save goes through.
    assert resp.context["run_version"] == str(RescueRun.objects.get(pk=run.pk).version)
    assert resp.context["form"]["score"].value() == 120


def test_run_edit_rejects_post_without_version(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=50)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    data = _run_edit_data(run, "", score=0)
    del data["version"]

    resp = client.post(_run_edit_url(tournament, stage.league, stage, run), data)

    assert resp.status_code == 409
    run.refresh_from_db()
    assert run.score == 50


def test_run_edit_committee_can_sign_off_a_scored_run(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=80)
    client.force_login(_staff(tournament, "rescue.committee"))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, version, status=RescueRun.Status.SIGNED),
    )

    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SIGNED


def test_run_edit_host_can_change_signed_run(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED, score=80)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, version, score=85),
    )

    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SIGNED, 85)


def test_public_anonymous_cannot_view_or_delete_runs(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage)

    resp = client.get(_runs_url(tournament, stage.league, stage))
    assert resp.status_code == 302

    resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run.pk]})
    assert resp.status_code == 302
    assert RescueRun.objects.filter(pk=run.pk).exists()


@pytest.mark.parametrize("page", ["maps", "map_editor", "schedule", "runs"])
def test_rescue_write_denial_names_the_role(client, page):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    league = stage.league
    url = {
        "maps": lambda: _maps_url(tournament, league, stage),
        "map_editor": lambda: _map_editor_url(
            tournament, league, stage, RescueMapFactory(stage=stage)
        ),
        "schedule": lambda: _schedule_url(tournament, league, stage),
        "runs": lambda: _runs_url(tournament, league, stage),
    }[page]()
    # Anonymous visitors are sent to login; a signed-in user without a role gets the
    # explained 403 naming the roles that may write here.
    client.force_login(UserFactory())
    resp = client.post(url, {})
    assert resp.status_code == 403
    assert (
        role_denied_message("Rescue committee and organizers", tournament) in resp.content.decode()
    )


# ---------------------------------------------------------------------------
# Pre-existing shell tests (stage create, sidebar/league-detail routing)
# ---------------------------------------------------------------------------


def test_rescue_stage_create_host_posts_rescue_stage_and_redirects_to_it(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    StageFactory(league=league, order=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _stage_create_url(tournament, league),
        {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE},
    )
    assert resp.status_code in (302, 303)
    stage = Stage.objects.get(league=league, name="Line run")
    assert stage.league_app == RESCUE_APP_LABEL
    assert stage.order == 3


def test_rescue_stage_create_404s_for_soccer_league_without_creating(client):
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _stage_create_url(tournament, league),
        {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE},
    )
    assert resp.status_code == 404
    assert league.stages.count() == 0


def test_sidebar_routes_rescue_stage_to_rescue_and_exposes_rescue_landing(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament, abbrev="RSC")
    rescue_stage = StageFactory(
        league=league,
        name="Line run",
        league_app=RESCUE_APP_LABEL,
        stage_type="line",
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    dashboard_url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    response = client.get(dashboard_url)
    html = response.content.decode()
    rescue_stage_url = _stage_url(tournament, league, rescue_stage)
    soccer_progress_url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": rescue_stage.pk},
    )

    assert response.status_code == 200
    assert f'href="{_landing_url(tournament)}"' in html
    assert f'href="{rescue_stage_url}"' in html
    assert "Line run" in html
    assert soccer_progress_url not in html


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


def _error_messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]


def test_round_and_field_delete_refused_when_pending_run_references_them(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    round_ = RescueRoundFactory(tournament=tournament)
    field = RescueFieldFactory(tournament=tournament)
    RescueRunFactory(stage=stage, round=round_, field=field, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        reverse("rescue:round_delete", kwargs={"slug": tournament.slug, "pk": round_.pk})
    )
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert RescueRound.objects.filter(pk=round_.pk).exists()

    resp = client.post(_fields_url(tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert Field.objects.filter(pk=field.pk).exists()


def test_map_delete_refused_when_pending_run_references_it(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage)
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_staff(tournament, "rescue.committee"))

    url = reverse(
        "rescue:stage_map_delete",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )
    resp = client.post(url)
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert RescueMap.objects.filter(pk=map_.pk).exists()


def test_csv_execute_skips_rows_with_unknown_team_or_round(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="Team0")
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    map_ = RescueMapFactory(stage=stage, name="M1")
    client.force_login(_staff(tournament, "rescue.committee"))

    csv_content = (
        "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
        f"{round_.name},Typo Team,{map_.name},{field.name},2026-07-17T09:00,1\n"
        f"Typo Round,{team.name},{map_.name},{field.name},2026-07-17T09:10,1\n"
        f",,{map_.name},{field.name},2026-07-17T09:20,1\n"
    ).encode()
    upload = io.BytesIO(csv_content)
    upload.name = "schedule.csv"
    client.post(
        _schedule_url(tournament, stage.league, stage), {"action": "import_csv", "file": upload}
    )
    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})

    runs = list(RescueRun.objects.filter(stage=stage))
    assert len(runs) == 1
    assert runs[0].team is None and runs[0].round is None
    warnings = " ".join(str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "warning")
    assert "Typo Team" in warnings
    assert "Typo Round" in warnings


def test_generator_keeps_runs_off_fields_the_league_may_not_use(client):
    """A rescue field linked to other leagues only is not offered, and a preview that names it
    (generated before the link changed, or imported) creates no run on it."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=2, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    data = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    assert client.post(url, data).status_code in (302, 303)
    maze = _rescue_league(tournament, abbrev="RM", name="Rescue Maze")
    fields[1].leagues.add(maze)

    client.post(url, {"action": "execute"})

    runs = RescueRun.objects.filter(stage=stage)
    assert runs.exists()
    assert not runs.filter(field=fields[1]).exists()
    resp = client.post(url, data)
    assert resp.status_code == 400
    assert "fields_" in resp.context["form"].errors


def test_generator_keeps_runs_off_test_fields(client):
    """A test field is for practice: like auto-place, the generator never puts runs on it."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=2, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    data = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    assert client.post(url, data).status_code in (302, 303)
    fields[1].is_test = True
    fields[1].save()

    client.post(url, {"action": "execute"})

    runs = RescueRun.objects.filter(stage=stage)
    assert runs.exists()
    assert not runs.filter(field=fields[1]).exists()
    assert client.post(url, data).status_code == 400


def test_generator_preview_shows_start_in_tournament_time_and_plain_round_names(client):
    tournament = TournamentFactory(is_public=False, timezone="Europe/Berlin")
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=1, n_fields=1, n_maps=1
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    form = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    client.post(url, form)

    html = client.get(url).content.decode()

    assert "<td>Fri 17 Jul 09:00</td>" in html
    assert "2026-07-17T09:00:00" not in html
    assert ">R0</option>" in html and f"{tournament}: R0" not in html
    assert "No rounds yet" not in html and "No maps yet" not in html


def test_schedule_page_links_to_rounds_and_maps_when_there_are_none(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    for tab in ("generator", "csv"):
        html = client.get(_schedule_url(tournament, stage.league, stage) + f"?tab={tab}").content
        html = html.decode()
        assert "No rounds yet." in html and "No maps yet." in html
        assert reverse("rescue:rounds", kwargs={"slug": tournament.slug}) in html
        assert _maps_url(tournament, stage.league, stage) in html
