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
from rescue.forms import RescueMapImportForm
from rescue.maps import format as map_format
from rescue.models import RescueMap, RescueRun
from rescue.tests import cms_maps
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
    stored = map_.definition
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
    assert map_.definition == stored


# ---------------------------------------------------------------------------
# Map editor: save grid, export, import
# ---------------------------------------------------------------------------


def test_map_editor_post_persists_the_document_and_its_columns(client):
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
            "definition_json": json.dumps(cms_maps.from_editor(definition, None)),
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
    document = map_.definition
    assert (document["format"], document["league"]) == ("rcj-rescue-map", "line")
    assert document["size"] == {"width": 5, "length": 6, "floors": 2}
    assert document["start"] == {"x": 0, "y": 0, "z": 0}
    assert document["start2"] == {"x": 1, "y": 0, "z": 1}
    tiles = {(t["x"], t["y"], t["z"]): t for t in document["tiles"]}
    assert tiles[0, 0, 0]["rotation"] == 90
    assert document["tile_set"]["designs"][tiles[1, 0, 1]["design"]]["image"] == "corner.png"
    speed_bump = next(e for e in document["elements"] if e["type"] == "speedbump")
    assert (speed_bump["tile"], speed_bump["attrs"]) == ([1, 0, 1], {"count": 1})


@pytest.mark.parametrize(
    "locked_status",
    [
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
    ],
    ids=["running", "scored", "signed"],
)
def test_map_editor_post_keeps_the_definition_when_a_related_run_is_locked(client, locked_status):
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
    stored = map_.definition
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
            "definition_json": json.dumps(cms_maps.from_editor(replacement_definition, None)),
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
    assert map_.definition == stored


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


def _document(**changes):
    """A Line map document built from the editor JSON helper, with ``changes`` on top."""
    return {**cms_maps.from_editor(_cms_map_definition(), None), **changes}


def _upload(document_or_bytes, name="map.json"):
    raw = (
        document_or_bytes
        if isinstance(document_or_bytes, bytes)
        else json.dumps(document_or_bytes).encode()
    )
    upload = io.BytesIO(raw)
    upload.name = name
    return upload


def test_map_export_is_the_map_document_and_imports_back_unchanged(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(
        stage=stage,
        name="CMS Final",
        width=5,
        length=6,
        height=2,
        duration_seconds=300,
        is_finished=True,
        definition=_cms_map_definition(),
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/json"
    exported = json.loads(resp.content)
    assert exported["format"] == "rcj-rescue-map"
    assert (exported["name"], exported["duration"], exported["finished"]) == (
        "CMS Final",
        300,
        True,
    )
    assert exported["size"] == {"width": 5, "length": 6, "floors": 2}

    other = RescueMapFactory(stage=stage, name="Blank")
    resp = client.post(
        _map_import_url(tournament, stage.league, stage, other), {"file": _upload(exported)}
    )
    assert resp.status_code in (302, 303)
    other.refresh_from_db()
    assert map_format.read(other.definition) == map_format.read(exported)
    entry = LogEntry.objects.get_for_object(other).latest("pk")
    assert (entry.additional_data["source"], entry.additional_data["import"]) == (
        "import",
        "rescue_map_json",
    )
    assert (other.name, other.width, other.length, other.height) == ("CMS Final 2", 5, 6, 2)
    assert (other.duration_seconds, other.is_finished) == (300, True)
    assert (other.live_victims, other.dead_victims) == (3, 2)


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b"not json", "not valid JSON"),
        (b'{"tiles": {}, "width": 3}', "not a map file of this site"),  # a CMS export
        (
            json.dumps({"format": "rcj-rescue-map", "version": 2}).encode(),
            "version 2",
        ),
        (
            json.dumps(
                {
                    "format": "rcj-rescue-map",
                    "version": 1,
                    "league": "maze",
                    "size": {"width": 2, "length": 2},
                }
            ).encode(),
            "this stage is line",
        ),
    ],
    ids=["not-json", "cms-export", "newer-version", "other-league"],
)
def test_a_file_that_is_not_a_map_of_this_stage_is_refused_with_the_first_problem(
    client, raw, problem
):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name="Old Map", width=4, length=4)
    before = map_.definition
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _map_import_url(tournament, stage.league, stage, map_), {"file": _upload(raw)}
    )
    assert resp.status_code in (302, 303)
    assert any(problem in str(m) for m in get_messages(resp.wsgi_request))
    map_.refresh_from_db()
    assert (map_.name, map_.definition) == ("Old Map", before)


def test_map_import_deduplicates_name_colliding_with_another_map(client):
    """Importing a file whose ``name`` collides with a *different* map in the same stage must not
    crash with an IntegrityError -- it renames the imported map instead (as "Duplicate" does)."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage, name="New Map")
    target = RescueMapFactory(stage=stage, name="Blank")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _map_import_url(tournament, stage.league, stage, target),
        {"file": _upload(_document(name="New Map"))},
    )
    assert resp.status_code in (302, 303)

    target.refresh_from_db()
    assert target.name != "New Map"
    assert target.name.startswith("New Map")
    assert RescueMap.objects.filter(stage=stage, name="New Map").count() == 1


NUL_RAW = [
    b'{"format": "rcj-rescue-map", "name": "a\x00b"}',
    b'{"format": "rcj-rescue-map", "name": "a\\u0000b"}',
]


@pytest.mark.parametrize("raw", NUL_RAW)
def test_map_import_with_nul_is_refused_and_map_unchanged(client, raw):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name="Old Map", width=4, length=4)
    definition = map_.definition
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _map_import_url(tournament, stage.league, stage, map_), {"file": _upload(raw)}
    )
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name == "Old Map"
    assert map_.definition == definition


@pytest.mark.parametrize("raw", NUL_RAW)
def test_map_import_form_reports_nul_as_file_error(raw):
    form = RescueMapImportForm({}, {"file": SimpleUploadedFile("map.json", raw)})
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
