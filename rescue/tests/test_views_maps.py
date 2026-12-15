"""Rescue maps: list, delete, the map editor, export and import."""

import io
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.forms import RescueMapImportForm, RescueMazeMapImportForm
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _cms_map_definition,
    _error_messages,
    _map_editor_url,
    _map_export_url,
    _map_import_url,
    _maps_url,
    _member,
    _run_stage,
    _staff,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Maps list + create (bound to editor) + delete
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Map editor: save grid, export, import
# ---------------------------------------------------------------------------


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


def test_a_stale_map_save_keeps_the_drafted_tiles_on_the_page(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, width=4, length=4)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _map_editor_url(tournament, stage.league, stage, map_)
    token = client.get(url).context["form"]["token"].value()
    map_.name = "Saved elsewhere"
    map_.save()

    definition = _cms_map_definition()
    resp = client.post(
        url,
        {
            "token": token,
            "name": "My draft",
            "width": definition["width"],
            "length": definition["length"],
            "height": definition["height"],
            "duration_seconds": definition["duration"],
            "live_victims": 0,
            "dead_victims": 0,
            "definition_json": json.dumps(definition),
        },
    )

    assert resp.status_code == 409
    assert b"data-stale-reload" in resp.content
    assert resp.context["map_definition"]["tiles"]["1,0,1"]["items"]["speedbumps"] == 1
    map_.refresh_from_db()
    assert map_.name == "Saved elsewhere" and "1,0,1" not in (map_.definition or {}).get(
        "tiles", {}
    )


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


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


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


def test_the_maps_page_lists_maps_in_natural_order(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    for name in ("Map 10", "Map 2", "Map 1"):
        RescueMapFactory(stage=stage, name=name)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_maps_url(tournament, stage.league, stage))

    assert [m.name for m in resp.context["maps"]] == ["Map 1", "Map 2", "Map 10"]
