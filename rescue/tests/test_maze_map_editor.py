"""The Rescue Maze map editor: the old editor's JSON through the bridge to the map document
(``rescue.maps.legacy_editor``, kept for the old judge screens), the editor's save route and the map
export and import.

Reuses the URL/fixture helpers from ``views_helpers`` rather than duplicating them -- the Maze
editor shares every route with the Line editor and only diverges in form class, template, and JSON
contract (see ``RescueMapEditorView`` dispatch in ``rescue/views/maps.py``). Deleted with the old
editors; the document's own rules are tested in ``test_map_format.py``.
"""

import io
import json

import pytest

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.elements.schema import role_tiles
from rescue.maps import format as map_format
from rescue.maps import legacy_editor
from rescue.models import RescueMap, RescueRun
from rescue.tests import cms_maps
from rescue.tests.factories import RescueMazeMapFactory, RescueRunFactory
from rescue.tests.maze_map_editor_helpers import _document_post_data, _maze_stage, maze_document
from rescue.tests.views_helpers import (
    _cms_maze_map_definition,
    _map_editor_url,
    _map_export_url,
    _map_import_url,
    _member,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# The bridge: editor JSON <-> map document
# ---------------------------------------------------------------------------


def document(**changes):
    data = _cms_maze_map_definition(**changes)
    return cms_maps.from_editor(data, None)


def test_a_maze_document_has_walls_on_edges_and_no_border():
    doc = document()
    assert (doc["league"], doc["size"]) == ("maze", {"width": 2, "length": 2, "floors": 1})
    assert role_tiles(doc, "start") == [(0, 0, 0)]
    # the middle wall between the two top tiles; the border is implicit
    assert {"x": 1, "y": 0, "z": 0, "side": "west"} in doc["walls"]
    assert all(w["x"] > 0 or w["side"] == "north" for w in doc["walls"])
    assert all(w["y"] > 0 or w["side"] == "west" for w in doc["walls"])
    ids = {e["id"] for e in doc["elements"]}
    assert {"checkpoint@0,0,0#0", "black@0,1,0#0", "phi@1,0,0#north"} <= ids


def test_the_editor_json_is_the_documents_walls_with_the_border_drawn_all_round():
    cells = legacy_editor.to_editor(document())["cells"]
    walls = {k for k, c in cells.items() if c["isWall"]}
    assert {"1,0,0", "3,0,0", "0,1,0", "4,3,0", "1,4,0", "3,4,0"} <= walls  # the border
    assert cells["3,1,0"]["tile"]["victims"]["top"] == "phi"
    assert cells["1,3,0"]["tile"]["black"] is True
    assert "0,0,0" not in cells  # even/even post is never kept


def test_the_editor_json_survives_a_round_trip_through_the_document():
    editor = legacy_editor.to_editor(document())
    again = legacy_editor.to_editor(cms_maps.from_editor(editor, None))
    assert again == editor


def test_cells_out_of_bounds_are_dropped():
    doc = document(width=1, length=1)
    assert [e["id"] for e in doc["elements"]] == ["checkpoint@0,0,0#0", "start@0,0,0#0"]


def test_an_invalid_start_is_no_start():
    assert not role_tiles(
        document(startTile={"x": 2, "y": 2, "z": 0}), "start"
    )  # even/even: no tile


def test_entry_league_strips_elevated_terrain_and_victims():
    data = _cms_maze_map_definition(leagueType="entry")
    data["cells"]["3,3,0"]["tile"] = {"ramp": True, "steps": True, "blue": True}
    doc = cms_maps.from_editor(data, None)
    assert doc["league_type"] == "entry"
    assert [e["type"] for e in doc["elements"]] == [
        "checkpoint",
        "black",
        "start",
    ]  # no ramp, no phi


def test_rings_are_kept_and_a_wrong_ring_becomes_the_colour_worth_nothing():
    data = _cms_maze_map_definition()
    data["cells"]["3,1,0"]["tile"] = {
        "victims": {"top": "cognitive"},
        "cognitiveTargets": {"top": {"rings": {"ring1": "K", "ring2": "purple", "ring3": "G"}}},
    }
    doc = cms_maps.from_editor(data, None)
    rings = next(e for e in doc["elements"] if e["type"] == "cognitive")["attrs"]["rings"]
    assert rings == ["K", "Y", "G", "Y", "Y"]
    editor = legacy_editor.to_editor(doc)["cells"]["3,1,0"]["tile"]["cognitiveTargets"]["top"]
    assert editor == {"rings": dict(zip(legacy_editor.RING_KEYS, rings, strict=True))}


def test_what_the_editor_cannot_show_survives_its_save(client):
    """A Smiley's state is an attribute of the placement; the old editor never sees it."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    stored = document()
    victim = next(e for e in stored["elements"] if e["type"] == "phi")
    victim["type"], victim["attrs"] = "smiley", {"state": "unharmed"}
    victim["id"] = "smiley@1,0,0#north"
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2, definition=stored)
    editor = legacy_editor.to_editor(map_.definition)
    again = cms_maps.from_editor(editor, map_)
    assert next(e for e in again["elements"] if e["type"] == "smiley")["attrs"] == {
        "state": "unharmed"
    }


# ---------------------------------------------------------------------------
# Editor POST: the map document
# ---------------------------------------------------------------------------


def post_editor(client, tournament, stage, map_, document, **overrides):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        _document_post_data(document, **overrides),
    )


def new_map(**kwargs):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    return tournament, stage, RescueMazeMapFactory(stage=stage, **kwargs)


def test_the_editor_stores_the_posted_document_with_the_form_fields_on_top(client):
    tournament, stage, map_ = new_map(name="Old Name")
    columns = (map_.live_victims, map_.dead_victims)
    document = {**maze_document(placed=[("phi", 1, 0, 0, "north")]), "name": "The document's"}
    resp = post_editor(
        client, tournament, stage, map_, document, name="Form name", league_type="entry"
    )
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    # The row's size follows the document (the builder has no size fields); finished is not the builder's.
    assert (map_.name, map_.width, map_.length, map_.height) == ("Form name", 3, 1, 1)
    assert map_.is_finished is False
    stored = map_.definition
    assert (stored["name"], stored["league_type"]) == ("Form name", "entry")
    assert [e["id"] for e in stored["elements"]] == ["start@0,0,0#0", "phi@1,0,0#north"]
    assert (map_.live_victims, map_.dead_victims) == columns  # Line-only columns stay as they were


def test_nothing_but_the_document_itself_blocks_a_save(client):
    """A victim on a black tile is a Must fix check on the page, not a save error."""
    tournament, stage, map_ = new_map()
    document = maze_document(placed=[("black", 1, 0, 0), ("phi", 1, 0, 0, "north")])
    assert post_editor(client, tournament, stage, map_, document).status_code in (302, 303)


@pytest.mark.parametrize(
    ("document", "sentence"),
    [
        (maze_document(start=None), "Set a starting tile before saving."),
        (
            {**maze_document(), "elements": [{"id": "a", "type": "phi", "tile": [9, 0, 0]}]},
            "x must be a whole number from 0 to 2.",
        ),
    ],
    ids=["no start", "off the map"],
)
def test_a_document_the_map_cannot_hold_is_refused_and_nothing_is_stored(
    client, document, sentence
):
    tournament, stage, map_ = new_map(name="Kept")
    resp = post_editor(client, tournament, stage, map_, document, name="Changed")
    assert resp.status_code == 400
    assert sentence in resp.content.decode().replace("&#x27;", "'")
    map_.refresh_from_db()
    assert map_.name == "Kept"


def test_duplicating_carries_the_league_type(client):
    tournament, stage, map_ = new_map(name="Original")
    resp = post_editor(
        client,
        tournament,
        stage,
        map_,
        maze_document(league_type="entry"),
        action="duplicate",
        league_type="entry",
    )
    assert resp.status_code in (302, 303)
    duplicate = RescueMap.objects.exclude(pk=map_.pk).get(stage=stage)
    assert (duplicate.name, duplicate.definition["league_type"]) == ("Maze Final copy", "entry")


def test_a_map_with_a_started_run_cannot_be_saved(client):
    tournament, stage, map_ = new_map()
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.RUNNING)
    resp = post_editor(client, tournament, stage, map_, maze_document())
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name != "Maze Final"


# ---------------------------------------------------------------------------
# Export / Import
# ---------------------------------------------------------------------------


def test_maze_map_export_is_the_document_and_imports_back_unchanged(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(
        stage=stage, name="Exported", width=2, length=2, definition=_cms_maze_map_definition()
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    exported = json.loads(resp.content)
    assert (exported["format"], exported["league"], exported["name"]) == (
        "rcj-rescue-map",
        "maze",
        "Exported",
    )
    assert "victims" not in exported  # Line-only live/dead capsule, not applicable to Maze

    target = RescueMazeMapFactory(stage=stage, name="Blank", width=1, length=1)
    upload = io.BytesIO(resp.content)
    upload.name = "maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, target), {"file": upload})
    assert resp.status_code in (302, 303)
    target.refresh_from_db()
    assert (target.name, target.width, target.length) == ("Exported 2", 2, 2)
    assert map_format.read(target.definition) == map_format.read(exported)


def test_maze_map_import_rejects_a_line_map(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    line = map_format.empty("line", name="Line shaped")
    upload = io.BytesIO(json.dumps(line).encode())
    upload.name = "line-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name != "Line shaped"


def test_maze_map_import_of_deeply_nested_json_is_refused_and_map_unchanged(client):
    """Nesting past the parser's recursion limit is a form error, not a 500."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, name="Old Map", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(b"[" * 200_000)
    upload.name = "maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name == "Old Map"


# ---------------------------------------------------------------------------
# Model-level validation still governs Maze stages
# ---------------------------------------------------------------------------
