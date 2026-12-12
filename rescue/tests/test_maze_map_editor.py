"""The Rescue Maze map editor: the old editor's JSON through the bridge to the map document
(``rescue.maps.legacy_editor``), and the editor's form and routes.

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
from rescue.maps import format as map_format
from rescue.maps import legacy_editor
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueMazeMapFactory, RescueRunFactory
from rescue.tests.maze_map_editor_helpers import _editor_post_data, _maze_stage
from rescue.tests.views_helpers import (
    _cms_maze_map_definition,
    _map_editor_url,
    _map_export_url,
    _map_import_url,
    _member,
    _staff,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# The bridge: editor JSON <-> map document
# ---------------------------------------------------------------------------


def document(**changes):
    data = _cms_maze_map_definition(**changes)
    return legacy_editor.from_editor(data, None)


def test_a_maze_document_has_walls_on_edges_and_no_border():
    doc = document()
    assert (doc["league"], doc["size"]) == ("maze", {"width": 2, "length": 2, "floors": 1})
    assert doc["start"] == {"x": 0, "y": 0, "z": 0}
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
    again = legacy_editor.to_editor(legacy_editor.from_editor(editor, None))
    assert again == editor


def test_cells_out_of_bounds_are_dropped():
    doc = document(width=1, length=1)
    assert [e["id"] for e in doc["elements"]] == ["checkpoint@0,0,0#0"]


def test_an_invalid_start_is_no_start():
    assert document(startTile={"x": 2, "y": 2, "z": 0})["start"] is None  # even/even: no tile


def test_entry_league_strips_elevated_terrain_and_victims():
    data = _cms_maze_map_definition(leagueType="entry")
    data["cells"]["3,3,0"]["tile"] = {"ramp": True, "steps": True, "blue": True}
    doc = legacy_editor.from_editor(data, None)
    assert doc["league_type"] == "entry"
    assert [e["type"] for e in doc["elements"]] == ["checkpoint", "black"]  # no ramp, no phi


def test_rings_are_kept_and_a_wrong_ring_becomes_the_colour_worth_nothing():
    data = _cms_maze_map_definition()
    data["cells"]["3,1,0"]["tile"] = {
        "victims": {"top": "cognitive"},
        "cognitiveTargets": {"top": {"rings": {"ring1": "K", "ring2": "purple", "ring3": "G"}}},
    }
    doc = legacy_editor.from_editor(data, None)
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
    again = legacy_editor.from_editor(editor, map_)
    assert next(e for e in again["elements"] if e["type"] == "smiley")["attrs"] == {
        "state": "unharmed"
    }


# ---------------------------------------------------------------------------
# Editor GET/POST
# ---------------------------------------------------------------------------


def test_maze_map_editor_get_renders_maze_template(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_editor_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert b"data-maze-editor" in resp.content
    assert b"Maze Map Editor" in resp.content
    assert b"rescue_maze_map_editor.js" in resp.content


def test_maze_map_editor_post_persists_cells_walls_and_league_type(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2, name="Old Name")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition()
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code in (302, 303), (
        resp.context["form"].errors if resp.status_code == 200 else None
    )

    map_.refresh_from_db()
    assert map_.name == "Maze Final"
    assert map_.width == 2
    assert map_.length == 2
    assert map_.is_finished is True
    document = map_.definition
    assert document["league_type"] == "standard"
    assert document["start"] == {"x": 0, "y": 0, "z": 0}
    ids = {e["id"] for e in document["elements"]}
    assert {"checkpoint@0,0,0#0", "phi@1,0,0#north"} <= ids
    assert {"x": 1, "y": 0, "z": 0, "side": "west"} in document["walls"]
    # Maze maps never touch the Line-only victim capsule columns.
    assert map_.live_victims == 2
    assert map_.dead_victims == 1


def test_maze_map_editor_blocks_save_without_start_tile(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition(startTile={"x": 0, "y": 0, "z": 0})
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code == 400  # re-rendered with a validation error, not redirected
    assert b"starting tile" in resp.content.lower()
    map_.refresh_from_db()
    assert map_.name != "Maze Final"  # nothing was persisted


def test_maze_map_editor_rejects_victim_sharing_a_black_tile(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition()
    definition["cells"]["1,3,0"]["tile"] = {"black": True, "victims": {"top": "psi"}}
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code == 400
    assert b"can&#x27;t share a cell" in resp.content or b"can't share a cell" in resp.content


def test_maze_map_editor_rejects_black_and_checkpoint_on_same_tile(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition()
    definition["cells"]["1,3,0"]["tile"] = {"black": True, "checkpoint": True}
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code == 400
    assert b"black and a checkpoint" in resp.content


def test_maze_map_editor_entry_league_strips_elevated_terrain_on_save(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition(leagueType="entry")
    definition["cells"]["3,3,0"]["tile"] = {"ramp": True, "steps": True, "blue": True}
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    # no ramp, stairs, blue tile and (the fixture's phi on the first row) victim for Entry
    assert [e["type"] for e in map_.definition["elements"]] == ["checkpoint", "black"]


def test_maze_map_editor_duplicate_carries_league_type(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2, name="Original")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition(leagueType="entry")
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        _editor_post_data(definition, action="duplicate"),
    )
    assert resp.status_code in (302, 303)
    duplicate = RescueMap.objects.exclude(pk=map_.pk).get(stage=stage)
    assert duplicate.name == "Maze Final copy"
    assert duplicate.definition["league_type"] == "entry"


def test_maze_map_editor_blocked_after_run_started(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.RUNNING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition()
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name != "Maze Final"  # save was rejected before form processing


def test_maze_map_editor_rejects_victim_on_tile_with_active_elevator(client):
    """An elevator/stairs tile (changeFloorTo pointing at a different
    floor) disables victim placement, matching ``isVictimDisabled()`` in
    ``maze_2026.js`` -- not just the tile-property flags."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2, height=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition(height=2)
    definition["cells"]["1,3,0"] = {"tile": {"changeFloorTo": 1, "victims": {"top": "phi"}}}
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code == 400
    assert b"floor transition" in resp.content


def test_maze_map_editor_saves_cognitive_target_rings(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=2, length=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    definition = _cms_maze_map_definition()
    definition["cells"]["3,1,0"]["tile"] = {
        "victims": {"top": "cognitive"},
        "cognitiveTargets": {
            "top": {"rings": {"ring1": "B", "ring2": "Y", "ring3": "Y", "ring4": "Y", "ring5": "Y"}}
        },
    }
    resp = client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _editor_post_data(definition)
    )
    assert resp.status_code in (302, 303), (
        client.get(_map_editor_url(tournament, stage.league, stage, map_)).context["form"].errors
        if resp.status_code == 200
        else None
    )
    map_.refresh_from_db()
    target = next(e for e in map_.definition["elements"] if e["type"] == "cognitive")
    assert (target["id"], target["edge"]) == ("cognitive@1,0,0#north", "north")
    assert target["attrs"]["rings"] == ["B", "Y", "Y", "Y", "Y"]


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
