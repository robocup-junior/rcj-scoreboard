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
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _line_map_document,
    _map_editor_url,
    _map_export_url,
    _map_import_url,
    _maps_url,
    _member,
    _run_stage,
    _staff,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a Line stage, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    return (
        tournament,
        _run_stage(tournament),
        _member(tournament, TournamentMembership.Role.HOST),
        _staff(tournament, "rescue.committee"),
    )


world = module_world(build_world)


# ---------------------------------------------------------------------------
# Maps list + create (bound to editor) + delete
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_map_delete_removes_row(client, world):
    tournament, stage, _host, committee = world
    map_ = RescueMapFactory(stage=stage)
    client.force_login(committee)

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


# ---------------------------------------------------------------------------
# Map editor: save grid, export, import
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_a_stale_map_save_keeps_the_drafted_tiles_on_the_page(client, world):
    tournament, stage, host, _committee = world
    map_ = RescueMapFactory(stage=stage, width=4, length=4)
    client.force_login(host)
    url = _map_editor_url(tournament, stage.league, stage, map_)
    token = client.get(url).context["form"]["token"].value()
    map_.name = "Saved elsewhere"
    map_.save()

    definition = _line_map_document(name="My draft")
    resp = client.post(
        url,
        {
            "token": token,
            "name": "My draft",
            "league_type": "standard",
            "live_victims": 0,
            "dead_victims": 0,
            "definition_json": json.dumps(definition),
        },
    )

    assert resp.status_code == 409
    assert b"data-stale-reload" in resp.content
    assert resp.context["map_document"]["tiles"] == definition["tiles"]
    map_.refresh_from_db()
    assert map_.name == "Saved elsewhere" and not map_.definition.get("tiles")


@pytest.mark.parametrize(
    "locked_status",
    [
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
    ],
    ids=["running", "scored", "signed"],
)
def test_map_editor_post_keeps_the_definition_when_a_related_run_is_locked(
    client, world, locked_status
):
    tournament, stage, host, _committee = world
    original_definition = _line_map_document(
        name="Locked Original",
        size={"width": 4, "length": 4, "floors": 2},
        finished=False,
        victims={"live": 1, "dead": 0},
    )
    map_ = RescueMapFactory(
        stage=stage,
        name="Locked Original",
        width=4,
        length=4,
        height=1,
        is_finished=False,
        live_victims=1,
        dead_victims=0,
        definition=original_definition,
    )
    stored = map_.definition
    RescueRunFactory(stage=stage, map=map_, status=locked_status)
    client.force_login(host)

    replacement_definition = _line_map_document(
        name="Mutated CMS Final",
        size={"width": 8, "length": 9, "floors": 3},
        finished=True,
        victims={"live": 7, "dead": 6},
    )
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        {
            "name": replacement_definition["name"],
            "live_victims": replacement_definition["victims"]["live"],
            "dead_victims": replacement_definition["victims"]["dead"],
            "league_type": "standard",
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
    assert map_.is_finished is False
    assert map_.live_victims == 1
    assert map_.dead_victims == 0
    assert map_.definition == stored


def test_map_export_filename_survives_quotes_line_breaks_and_accents(client, world):
    tournament, stage, _host, committee = world
    map_ = RescueMapFactory(stage=stage, name='Žilina "A"\r\nX-Evil: 1', is_finished=True)
    client.force_login(committee)

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert resp["Content-Disposition"] == (
        "attachment; filename*=utf-8''%C5%BDilina%20%22A%22%0D%0AX-Evil%3A%201.json"
    )


def _upload(document_or_bytes, name="map.json"):
    raw = (
        document_or_bytes
        if isinstance(document_or_bytes, bytes)
        else json.dumps(document_or_bytes).encode()
    )
    upload = io.BytesIO(raw)
    upload.name = name
    return upload


@pytest.mark.sweep
def test_map_export_is_the_map_document_and_imports_back_unchanged(client, world):
    tournament, stage, host, _committee = world
    map_ = RescueMapFactory(
        stage=stage,
        name="CMS Final",
        width=5,
        length=6,
        height=2,
        is_finished=True,
        definition=_line_map_document(),
    )
    client.force_login(host)

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/json"
    exported = json.loads(resp.content)
    assert exported["format"] == "rcj-rescue-map"
    assert (exported["name"], exported["finished"]) == ("CMS Final", True)
    assert "duration" not in exported
    assert exported["size"] == {"width": 5, "length": 6, "floors": 2}

    other = RescueMapFactory(stage=stage, name="Blank")
    resp = client.post(
        _map_import_url(tournament, stage.league, stage, other), {"file": _upload(exported)}
    )
    assert resp.status_code in (302, 303)
    other.refresh_from_db()
    assert map_format.read(other.definition) == {**map_format.read(exported), "finished": False}
    entry = LogEntry.objects.get_for_object(other).latest("pk")
    assert (entry.additional_data["source"], entry.additional_data["import"]) == (
        "import",
        "rescue_map_json",
    )
    assert (other.name, other.width, other.length, other.height) == ("CMS Final 2", 5, 6, 2)
    assert other.is_finished is False  # a file never makes a map ready: the check does (D95)
    assert (other.live_victims, other.dead_victims) == (3, 2)


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b"not json", "not valid JSON"),
        (b'{"tiles": {}, "width": 3}', "not a map file of this site"),  # a CMS export
        (
            json.dumps({"format": "rcj-rescue-map", "version": 3}).encode(),
            "version 3",
        ),
        (
            json.dumps({"format": "rcj-rescue-map", "version": 1}).encode(),
            "older format; redraw it",
        ),
        (
            json.dumps(
                {
                    "format": "rcj-rescue-map",
                    "version": 2,
                    "league": "maze",
                    "size": {"width": 2, "length": 2},
                }
            ).encode(),
            "this stage is line",
        ),
        (b'{"format": "rcj-rescue-map\x00"}', "NUL"),
    ],
    ids=["not-json", "cms-export", "newer-version", "version-1", "other-league", "nul"],
)
def test_a_file_that_is_not_a_map_of_this_stage_is_refused_with_the_first_problem(
    client, world, raw, problem
):
    tournament, stage, host, _committee = world
    map_ = RescueMapFactory(stage=stage, name="Old Map", width=4, length=4)
    before = map_.definition
    client.force_login(host)

    resp = client.post(
        _map_import_url(tournament, stage.league, stage, map_), {"file": _upload(raw)}
    )
    assert resp.status_code in (302, 303)
    assert any(problem in str(m) for m in get_messages(resp.wsgi_request))
    map_.refresh_from_db()
    assert (map_.name, map_.definition) == ("Old Map", before)


def test_a_stale_import_does_not_replace_an_edited_map(client, world):
    tournament, stage, host, _committee = world
    client.force_login(host)
    host_client = client
    map_ = RescueMapFactory(stage=stage)
    url = _map_editor_url(tournament, stage.league, stage, map_)
    token = host_client.get(url).context["import_form"]["token"].value()
    map_.name = "Edited elsewhere"
    map_.save()
    response = host_client.post(
        _map_import_url(tournament, stage.league, stage, map_),
        {"token": token, "file": _upload(_line_map_document())},
    )
    assert response.status_code == 409
    assert response.context["latest_url"] == url
    map_.refresh_from_db()
    assert map_.name == "Edited elsewhere"


NUL_RAW = [
    b'{"format": "rcj-rescue-map", "name": "a\x00b"}',
    b'{"format": "rcj-rescue-map", "name": "a\\u0000b"}',
]


@pytest.mark.parametrize("raw", NUL_RAW)
def test_map_import_form_reports_nul_as_file_error(raw):
    form = RescueMapImportForm({}, {"file": SimpleUploadedFile("map.json", raw)})
    assert not form.is_valid()
    assert "NUL" in form.errors["file"][0]
    assert "Excel" not in form.errors["file"][0]


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (RescueRun.Status.PENDING, "Maps used by a run cannot be deleted."),
        (RescueRun.Status.RUNNING, "Maps cannot be deleted after a run has started."),
    ],
    ids=["pending", "running"],
)
def test_map_delete_refused_when_a_run_references_it(client, world, status, words):
    tournament, stage, _host, committee = world
    map_ = RescueMapFactory(stage=stage)
    RescueRunFactory(stage=stage, map=map_, status=status)
    client.force_login(committee)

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
    assert _error_messages(resp) == [words]
    assert RescueMap.objects.filter(pk=map_.pk).exists()
