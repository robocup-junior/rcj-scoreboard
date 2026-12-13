"""The bridge to the current browser builders (``rescue/maps/legacy_builder.py``): what they load is
the version 1 shape, what they post comes back as version 2 on top of the stored map."""

import copy

import pytest

from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.maps import legacy_builder as bridge
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.maze_map_editor_helpers import maze_document


def maze():
    return maze_document(
        size=(3, 2, 2),
        walls=[(1, 0, 0, "west")],
        tiles=[(2, 1, 0, 1)],
        placed=[
            ("checkpoint", 0, 0, 0),
            ("cognitive", 1, 1, 0, "south", {"rings": ["K", "R", "Y", "G", "B"]}),
        ],
    )


def test_a_maze_loads_with_stairs_and_edges_and_comes_back_as_the_same_document():
    doc = maze()
    old = bridge.to_old(doc)
    assert old["version"] == 1 and "types" not in old and "holes" not in old
    assert old["tiles"] == [{"x": 2, "y": 1, "z": 0, "stairs_to": 1}]
    assert [e["edge"] for e in old["elements"] if e["type"] == "cognitive"] == ["south"]
    assert all(e["type"] != "floor_change" for e in old["elements"])
    assert map_format.read(bridge.from_old(copy.deepcopy(old), doc)) == doc


def test_a_line_loads_with_counts_and_strokes_and_comes_back_as_the_same_document():
    drawn = {
        "kind": "drawing",
        "shapes": [
            {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]}
        ],
        "links": [{"input": "in_gap", "count": 2}],
    }
    doc = line_doc(["d* h goal"], {(1, 0): {"obstacle": 2}}, extra_designs={"d": drawn})
    old = bridge.to_old(doc)
    design = old["tile_set"]["designs"]["d"]
    assert design["attrs"] == {"gap": 2} and design["drawing"]["strokes"] == drawn["shapes"]
    assert old["tiles"][0]["index"] == [] and old["tiles"][0]["level_up"] is None
    assert map_format.read(bridge.from_old(copy.deepcopy(old), doc)) == doc


def test_what_the_old_builders_cannot_say_is_kept_from_the_stored_map():
    doc = line_doc(["h* h goal"])
    doc["tiles"][1]["mirror"] = True
    doc["elements"].append(
        {"id": "fc", "type": "floor_change", "tile": [0, 0, 0], "attrs": {"to": 1}}
    )
    doc["size"]["floors"] = 2
    doc = map_format.read(doc)
    again = map_format.read(bridge.from_old(bridge.to_old(doc), doc))
    assert again["tiles"][1]["mirror"] is True
    assert [e["type"] for e in again["elements"]] == ["floor_change"]


def test_a_version_2_document_passes_through_and_a_posted_old_type_gets_its_seed_type():
    doc = maze()
    assert bridge.from_old(doc, doc) is doc
    old = {
        **bridge.to_old(doc),
        "elements": [{"id": "n", "type": "black", "tile": [1, 1, 0], "attrs": {}}],
    }
    blank = map_format.empty("maze", width=3, length=2, floors=2)
    new = map_format.read(bridge.from_old(old, blank))
    assert "black" in {t["id"] for t in new["types"]}


@pytest.mark.parametrize(
    ("type_id", "place", "kind", "state"),
    [
        ("phi", "edge", "victim", None),
        ("smiley", "edge", "victim", "map"),
        ("cognitive", "edge", "victim", "rings"),
    ],
)
def test_a_victim_type_has_the_old_shape_with_its_state_and_computed_tile_kind(
    type_id, place, kind, state
):
    old = bridge.old_type(seed_types("maze")[type_id])
    assert (old["place"], old["store"]["kind"]) == (place, kind)
    attributes = {a["key"]: a for a in old["attributes"]}
    assert attributes["tile_kind"]["source"] == "computed:tile_kind"
    assert (attributes["state"]["source"] if state else "state" in attributes) == (state or False)
    assert old["scored_by"]["input"] == "in_victims"


def test_the_black_tile_and_the_start_tile_wall_the_tile_in_the_old_flags():
    types = {t["id"]: bridge.old_type(t) for t in map_format.empty("maze")["types"]}
    black = bridge.old_type(seed_types("maze")["black"])
    assert black["flags"] == {"no_entry": True, "virtual_wall": True} and black["store"] == {
        "kind": "flag"
    }
    assert (
        types["start"]["flags"] == {"virtual_wall": True}
        and types["start"]["store"]["kind"] == "start"
    )
    assert "floor_change" not in {
        t["id"] for t in bridge.old_types(map_format.empty("maze")["types"])
    }


@pytest.mark.django_db
def test_the_maze_editor_saves_what_the_old_builder_posts_as_a_version_2_document(
    host_client, tournament
):
    from rescue.tests.factories import RescueMazeMapFactory
    from rescue.tests.maze_map_editor_helpers import _document_post_data, _maze_stage
    from rescue.tests.views_helpers import _map_editor_url

    stage = _maze_stage(tournament)
    doc = maze()
    map_ = RescueMazeMapFactory(stage=stage, definition=doc)
    old = {**bridge.to_old(doc), "walls": [{"x": 1, "y": 1, "z": 0, "side": "west"}]}
    resp = host_client.post(
        _map_editor_url(tournament, stage.league, stage, map_), _document_post_data(old)
    )
    assert resp.status_code == 302
    map_.refresh_from_db()
    saved = map_format.read(map_.definition)
    assert saved["version"] == 2 and saved["walls"] == [{"x": 1, "y": 1, "z": 0, "side": "west"}]
    assert [e["type"] for e in saved["elements"] if e["type"] == "floor_change"] == ["floor_change"]
