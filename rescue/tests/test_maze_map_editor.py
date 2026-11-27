"""Regression tests for the Rescue Maze map editor.

Reuses the URL/fixture helpers from ``views_helpers`` rather than duplicating
them -- the Maze editor shares every route with the Line editor and only
diverges in form class, template, and JSON contract (see
``RescueMapEditorView`` dispatch in ``rescue/views/maps.py``).
"""

import io
import json

import pytest

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.forms import cognitive_ring_status, normalize_maze_map_definition
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _map_editor_url,
    _map_export_url,
    _map_import_url,
    _member,
    _run_stage,
    _staff,
)

pytestmark = pytest.mark.django_db


def _maze_stage(tournament=None):
    return _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)


def _cms_maze_map_definition(**overrides):
    """A 2x2-tile maze: (1,1) is the checkpointed start, (3,1) carries a
    top-edge victim, (1,3) is black/impassable, connected to start via the
    open wall at (1,2); every other edge is walled."""

    definition = {
        "name": "Maze Final",
        "width": 2,
        "length": 2,
        "height": 1,
        "duration": 480,
        "finished": True,
        "leagueType": "standard",
        "startTile": {"x": 1, "y": 1, "z": 0},
        "cells": {
            "1,0,0": {"isWall": True},
            "0,1,0": {"isWall": True},
            "2,1,0": {"isWall": True},
            "3,0,0": {"isWall": True},
            "4,1,0": {"isWall": True},
            "3,2,0": {"isWall": True},
            "0,3,0": {"isWall": True},
            "2,3,0": {"isWall": True},
            "1,4,0": {"isWall": True},
            "4,3,0": {"isWall": True},
            "3,4,0": {"isWall": True},
            "1,1,0": {"tile": {"checkpoint": True}},
            "3,1,0": {"tile": {"victims": {"top": "PHI"}}},
            "1,3,0": {"tile": {"black": True}},
            "3,3,0": {"tile": {}},
        },
    }
    definition.update(overrides)
    return definition


def _editor_post_data(definition, **overrides):
    data = {
        "action": "save",
        "name": definition["name"],
        "width": definition["width"],
        "length": definition["length"],
        "height": definition["height"],
        "duration_seconds": definition["duration"],
        "is_finished": "on" if definition["finished"] else "",
        "league_type": definition["leagueType"],
        "definition_json": json.dumps(definition),
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# normalize_maze_map_definition
# ---------------------------------------------------------------------------


def test_normalize_maze_definition_classifies_tiles_walls_and_posts():
    data = _cms_maze_map_definition()
    definition = normalize_maze_map_definition(data)
    assert definition["cells"]["1,1,0"]["isTile"] is True
    assert definition["cells"]["1,0,0"]["isWall"] is True
    assert "0,0,0" not in definition["cells"]  # even/even post is never kept
    assert definition["cells"]["3,1,0"]["tile"]["victims"]["top"] == "PHI"


def test_normalize_maze_definition_drops_out_of_bounds_cells():
    data = _cms_maze_map_definition(width=1, length=1)  # shrinks the grid to 1 tile
    definition = normalize_maze_map_definition(data)
    assert "3,1,0" not in definition["cells"]  # was in-bounds for width=2, not width=1
    assert "1,1,0" in definition["cells"]


def test_normalize_maze_definition_rejects_invalid_start_as_sentinel():
    data = _cms_maze_map_definition(startTile={"x": 2, "y": 2, "z": 0})  # even/even: illegal
    definition = normalize_maze_map_definition(data)
    assert definition["startTile"] == {"x": 0, "y": 0, "z": 0}


def test_normalize_maze_definition_entry_league_strips_elevated_terrain():
    data = _cms_maze_map_definition()
    data["cells"]["3,3,0"]["tile"] = {
        "ramp": True,
        "steps": True,
        "blue": True,
    }
    data["leagueType"] = "entry"
    definition = normalize_maze_map_definition(data)
    tile = definition["cells"]["3,3,0"]["tile"]
    assert tile["ramp"] is False
    assert tile["steps"] is False
    assert tile["blue"] is False


def test_normalize_maze_definition_entry_league_clears_victims_and_cognitive_targets():
    """Entry league drops the whole victim/cognitive-target placement UI,
    not just elevated terrain (source: ``maze_editor_modal_2026.html``'s
    ``ng-if="leagueType == 'standard'"`` around the entire victim table)."""
    data = _cms_maze_map_definition(leagueType="entry")
    definition = normalize_maze_map_definition(data)
    tile = definition["cells"]["3,1,0"]["tile"]
    assert tile["victims"]["top"] == "None"
    assert tile["cognitiveTargets"]["top"] is None


def test_normalize_maze_definition_parses_cognitive_target_rings():
    data = _cms_maze_map_definition()
    data["cells"]["3,1,0"]["tile"] = {
        "victims": {"top": "Cognitive"},
        "cognitiveTargets": {
            "top": {"rings": {"ring1": "K", "ring2": "R", "ring3": "Y", "ring4": "G", "ring5": "B"}}
        },
    }
    definition = normalize_maze_map_definition(data)
    tile = definition["cells"]["3,1,0"]["tile"]
    assert tile["victims"]["top"] == "Cognitive"
    assert tile["cognitiveTargets"]["top"]["rings"] == {
        "ring1": "K",
        "ring2": "R",
        "ring3": "Y",
        "ring4": "G",
        "ring5": "B",
    }
    # Only the Cognitive-typed edge gets a rings payload; the rest stay None.
    assert tile["cognitiveTargets"]["right"] is None


def test_normalize_maze_definition_invalid_ring_color_defaults_to_yellow():
    data = _cms_maze_map_definition()
    data["cells"]["3,1,0"]["tile"] = {
        "victims": {"top": "Cognitive"},
        "cognitiveTargets": {"top": {"rings": {"ring1": "purple", "ring2": None}}},
    }
    definition = normalize_maze_map_definition(data)
    rings = definition["cells"]["3,1,0"]["tile"]["cognitiveTargets"]["top"]["rings"]
    assert rings["ring1"] == "Y"
    assert rings["ring2"] == "Y"
    assert rings["ring3"] == "Y"  # missing key also defaults


@pytest.mark.parametrize(
    "rings,expected_status",
    [
        (
            {"ring1": "Y", "ring2": "Y", "ring3": "Y", "ring4": "B", "ring5": "R"},
            "stable",
        ),  # 0+0+0+2-1=1
        (
            {"ring1": "B", "ring2": "B", "ring3": "Y", "ring4": "Y", "ring5": "Y"},
            "dummy",
        ),  # 2+2+0+0+0=4
        (
            {"ring1": "Y", "ring2": "Y", "ring3": "Y", "ring4": "Y", "ring5": "Y"},
            "unharmed",
        ),  # 0+0+0+0+0=0
        (
            {"ring1": "B", "ring2": "Y", "ring3": "Y", "ring4": "Y", "ring5": "Y"},
            "harmed",
        ),  # 2+0+0+0+0=2
        ({"ring1": "K", "ring2": "K", "ring3": "K", "ring4": "K", "ring5": "K"}, "dummy"),  # -10
    ],
)
def test_cognitive_ring_status_matches_documented_thresholds(rings, expected_status):
    """2=harmed, 1=stable, 0=unharmed, anything else=dummy (source:
    ``helper/mazeMapPDF.js`` ``getVictimStatus``)."""
    assert cognitive_ring_status(rings) == expected_status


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


def test_line_stage_still_uses_line_template_after_dispatch_refactor(client):
    """Boundary check: adding Maze dispatch must not change Line's editor."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_LINE)
    map_ = RescueMapFactory(stage=stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_editor_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert b"data-map-editor" in resp.content
    assert b"Line Map Editor" in resp.content
    assert b"rescue_map_editor.js" in resp.content
    # The editor reads its tile types from this script, so it must load first.
    assert (
        0 <= resp.content.find(b"rescue_map_tiles.js") < resp.content.find(b"rescue_map_editor.js")
    )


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
    assert map_.definition["leagueType"] == "standard"
    assert map_.definition["startTile"] == {"x": 1, "y": 1, "z": 0}
    assert map_.definition["cells"]["1,1,0"]["tile"]["checkpoint"] is True
    assert map_.definition["cells"]["3,1,0"]["tile"]["victims"]["top"] == "PHI"
    assert map_.definition["cells"]["1,0,0"]["isWall"] is True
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
    definition["cells"]["1,3,0"]["tile"] = {"black": True, "victims": {"top": "PSI"}}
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
    tile = map_.definition["cells"]["3,3,0"]["tile"]
    assert tile["ramp"] is False
    assert tile["steps"] is False
    assert tile["blue"] is False
    # The fixture's PHI victim on 3,1,0 must also be stripped for Entry.
    victim_tile = map_.definition["cells"]["3,1,0"]["tile"]
    assert victim_tile["victims"]["top"] == "None"
    assert victim_tile["cognitiveTargets"]["top"] is None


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
    assert duplicate.definition["leagueType"] == "entry"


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
    definition["cells"]["1,3,0"] = {"tile": {"changeFloorTo": 1, "victims": {"top": "PHI"}}}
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
        "victims": {"top": "Cognitive"},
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
    tile = map_.definition["cells"]["3,1,0"]["tile"]
    assert tile["victims"]["top"] == "Cognitive"
    rings = tile["cognitiveTargets"]["top"]["rings"]
    assert rings["ring1"] == "B"
    assert cognitive_ring_status(rings) == "harmed"  # single ring2 value B == +2


# ---------------------------------------------------------------------------
# Export / Import
# ---------------------------------------------------------------------------


def test_maze_map_export_returns_cell_definition_without_line_victim_capsule(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(
        stage=stage, name="Exported", width=2, length=2, definition=_cms_maze_map_definition()
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_map_export_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    payload = json.loads(resp.content)
    assert payload["name"] == "Exported"
    assert payload["cells"]["1,1,0"]["tile"]["checkpoint"] is True
    assert payload["startTile"] == {"x": 1, "y": 1, "z": 0}
    assert "victims" not in payload  # Line-only live/dead capsule, not applicable to Maze


def test_maze_map_import_accepts_cms_definition_and_updates_columns(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, name="Old Map", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps(_cms_maze_map_definition()).encode())
    upload.name = "maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)

    map_.refresh_from_db()
    assert map_.name == "Maze Final"
    assert map_.width == 2
    assert map_.length == 2
    assert map_.is_finished is True
    assert map_.definition["cells"]["3,1,0"]["tile"]["victims"]["top"] == "PHI"
    assert map_.definition["startTile"] == {"x": 1, "y": 1, "z": 0}


def test_maze_map_import_deduplicates_name_colliding_with_another_map(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    RescueMazeMapFactory(stage=stage, name="Maze Final")
    target = RescueMazeMapFactory(stage=stage, name="Blank", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps(_cms_maze_map_definition()).encode())
    upload.name = "maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, target), {"file": upload})
    assert resp.status_code in (302, 303)

    target.refresh_from_db()
    assert target.name != "Maze Final"
    assert target.name.startswith("Maze Final")
    assert RescueMap.objects.filter(stage=stage, name="Maze Final").count() == 1


def test_maze_map_import_rejects_line_shaped_file(client):
    """A Line ``tiles``-only export has no ``cells`` key -- the Maze import
    form must reject it rather than silently accepting an empty maze."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps({"name": "Line shaped", "tiles": {}}).encode())
    upload.name = "line-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name != "Line shaped"


def test_maze_map_import_with_escaped_nul_is_refused_and_map_unchanged(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, name="Old Map", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    upload = io.BytesIO(json.dumps({**_cms_maze_map_definition(), "name": "a\x00b"}).encode())
    assert b"\\u0000" in upload.getvalue()
    upload.name = "maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    assert map_.name == "Old Map"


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


def test_maze_map_import_accepts_legacy_pre_2026_victim_export(client):
    """A real 2025-era CMS export still uses H/S/U/Red/Yellow/Green --
    importing it must not crash or silently drop the victim."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, name="Old Map", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    legacy_definition = _cms_maze_map_definition(width=1, length=1)
    legacy_definition["cells"] = {
        "1,0,0": {"isWall": True},
        "0,1,0": {"isWall": True},
        "2,1,0": {"isWall": True},
        "1,2,0": {"isWall": True},
        "1,1,0": {"tile": {"checkpoint": True, "victims": {"right": "Red"}}},
    }
    upload = io.BytesIO(json.dumps(legacy_definition).encode())
    upload.name = "legacy-maze-map.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, map_), {"file": upload})
    assert resp.status_code in (302, 303)

    map_.refresh_from_db()
    assert map_.definition["cells"]["1,1,0"]["tile"]["victims"]["right"] == "Red"


# ---------------------------------------------------------------------------
# Model-level validation still governs Maze stages
# ---------------------------------------------------------------------------
