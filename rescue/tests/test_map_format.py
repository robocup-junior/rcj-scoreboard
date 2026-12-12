"""The map document ``rcj-rescue-map`` (``rescue/maps/format.py``): it round-trips, refuses what
breaks its shape with a sentence naming the first problem, and keeps what it does not know."""

import copy
import json
from types import SimpleNamespace

import pytest

from rescue.maps import format as map_format
from rescue.maps import legacy_editor
from rescue.maps import model as map_model
from rescue.maps.format import MapFormatError
from rescue.rules.layout import element_types as et
from rescue.tests.views_helpers import _cms_maze_map_definition, _map_with_two_checkpoints


def line_doc():
    return legacy_editor.from_editor(_map_with_two_checkpoints(), None)


def maze_doc():
    return legacy_editor.from_editor(_cms_maze_map_definition(), None)


def maze_with(**changes):
    return {**map_format.empty("maze", width=3, length=2, floors=2), **changes}


@pytest.mark.parametrize("make", [line_doc, maze_doc], ids=["line", "maze"])
def test_a_map_exports_and_imports_back_unchanged(make):
    doc = make()
    text = map_format.export(doc)
    again = map_format.load_text(text)
    assert again == doc
    assert map_format.export(again) == text  # and the file is the same text


def test_the_documents_of_the_two_leagues_say_what_they_hold():
    maze = maze_doc()
    assert (maze["league"], maze["league_type"], maze["start"]) == (
        "maze",
        "standard",
        {"x": 0, "y": 0, "z": 0},
    )
    assert {"x": 1, "y": 0, "z": 0, "side": "west"} in maze["walls"]
    line = line_doc()
    assert [t["index"] for t in line["tiles"]] == [[0], [1], [2], [3], [4]]
    assert sorted({e["type"] for e in line["elements"]}) == ["checkpoint"]
    assert line["path"] == {"count": 7, "evacuation_lop_index": 1}


def test_the_border_is_implicit_and_never_stored():
    doc = maze_with(
        walls=[
            {"x": 0, "y": 0, "z": 0, "side": "west"},  # the border
            {"x": 2, "y": 0, "z": 0, "side": "north"},  # the border
            {"x": 1, "y": 1, "z": 0, "side": "north"},
        ]
    )
    assert map_format.read(doc)["walls"] == [{"x": 1, "y": 1, "z": 0, "side": "north"}]


def test_a_map_is_the_same_whatever_order_its_walls_and_tiles_come_in():
    walls = [{"x": x, "y": 1, "z": 0, "side": "west"} for x in (2, 1)]
    tiles = [{"x": 2, "y": 0, "z": 1, "stairs_to": 0}, {"x": 0, "y": 0, "z": 0, "stairs_to": 1}]
    assert map_format.read(maze_with(walls=walls, tiles=tiles)) == map_format.read(
        maze_with(walls=walls[::-1], tiles=tiles[::-1])
    )


def test_a_stair_to_the_floor_the_tile_is_on_is_no_stair():
    doc = maze_with(tiles=[{"x": 0, "y": 0, "z": 1, "stairs_to": 1}])
    assert map_format.read(doc)["tiles"] == []


def test_unknown_types_and_attributes_survive_and_known_ones_are_not_asked_about_without_types():
    element = {
        "id": "gizmo@1,1,0#0",
        "type": "gizmo",
        "tile": [1, 1, 0],
        "attrs": {"colour": "mauve", "turns": 3, "tags": ["a", "b"], "on": True},
    }
    smiley = {
        "id": "smiley@0,0,0#north",
        "type": "smiley",
        "tile": [0, 0, 0],
        "edge": "north",
        "attrs": {"state": "grumpy"},
    }
    doc = map_format.read(maze_with(elements=[element, smiley]))
    assert doc["elements"] == [element, smiley]


@pytest.mark.parametrize(
    ("attrs", "problem"),
    [
        ({"state": "grumpy"}, "state must be one of harmed, stable, unharmed"),
        ({"rings": ["K", "K"]}, "rings must be 5 rings"),
    ],
)
def test_with_the_types_of_a_rule_set_the_attributes_of_the_known_ones_are_checked_too(
    attrs, problem
):
    types = et.standard_types("maze")
    victim = {"id": "v", "type": "smiley" if "state" in attrs else "cognitive", "tile": [0, 0, 0]}
    doc = maze_with(elements=[{**victim, "edge": "north", "attrs": attrs}])
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(doc, types)
    map_format.read(doc)  # without types it is only shape


def test_a_ring_that_is_no_colour_of_the_rule_is_refused():
    victim = {
        "id": "c",
        "type": "cognitive",
        "tile": [0, 0, 0],
        "edge": "east",
        "attrs": {"rings": ["K", "R", "Y", "G", "Z"]},
    }
    with pytest.raises(MapFormatError, match="each one of K, R, Y, G, B"):
        map_format.read(maze_with(elements=[victim]), et.standard_types("maze"))


LINE_ZONE = {
    "image": "evac.png",
    "paths": {},
    "attrs": {},
    "zone": True,
}


def line_with(**changes):
    doc = copy.deepcopy(line_doc())
    doc["tile_set"]["designs"]["zone"] = LINE_ZONE
    doc["tiles"].append({**doc["tiles"][0], "x": 4, "y": 1, "design": "zone", "index": []})
    return {**doc, **changes}


def test_line_walls_may_only_touch_the_evacuation_zone():
    inside = {"x": 4, "y": 1, "z": 0, "side": "west"}  # the zone tile's own west edge
    beside = {"x": 4, "y": 2, "z": 0, "side": "north"}  # its south edge, seen from the tile below
    assert map_format.read(line_with(walls=[inside, beside]))["walls"] == [inside, beside]
    far = {"x": 1, "y": 1, "z": 0, "side": "north"}
    with pytest.raises(MapFormatError, match="does not touch the evacuation zone"):
        map_format.read(line_with(walls=[inside, far]))


REFUSED = [
    ("not a dict", "not a map file of this site"),
    ({"format": "other"}, "not a map file of this site"),
    ({"format": "rcj-rescue-map", "version": 2}, "version 2; this site reads version 1"),
    ({"format": "rcj-rescue-map", "version": 1, "league": "soccer"}, "league must be line or maze"),
    (maze_with(size={"width": 0, "length": 2}), "width must be a whole number from 1 to 100"),
    (maze_with(size={"width": 3, "length": 2, "floors": 11}), "floors must be a whole number"),
    (maze_with(duration=-1), "duration must be a whole number from 0 to 86400"),
    (maze_with(name="x" * 201), "name must be text of at most 200"),
    (maze_with(start={"x": 3, "y": 0, "z": 0}), "start tile: x must be a whole number from 0 to 2"),
    (maze_with(league_type="hard"), "league type must be standard or entry"),
    (maze_with(walls=[{"x": 0, "y": 5, "z": 0, "side": "north"}]), "Wall 1: y must be"),
    (maze_with(walls=[{"x": 0, "y": 1, "z": 0, "side": "east"}]), "Wall 1: side must be one of"),
    (maze_with(tiles=[{"x": 9, "y": 0, "z": 0}]), "Tile 1: x must be"),
    (
        maze_with(elements=[{"id": "a", "type": "x y", "tile": [0, 0, 0]}]),
        "type must be a plain word",
    ),
    (maze_with(elements=[{"id": "a", "type": "x", "tile": [0, 9, 0]}]), "Element a: y must be"),
    (maze_with(elements=[{"id": "a", "type": "x", "tile": [0, 0]}]), "must be a tile"),
    (
        maze_with(elements=[{"id": "a", "type": "x", "tile": [0, 0, 0], "edge": "up"}]),
        "edge must be",
    ),
    (
        maze_with(elements=[{"id": "a", "type": "x", "tile": [0, 0, 0], "attrs": {"n": {"a": 1}}}]),
        "attribute n must be a plain value",
    ),
    (
        maze_with(
            elements=[{"id": "a", "type": "x", "tile": [0, 0, 0]}] * 2,
        ),
        "Element id a is used twice",
    ),
    (maze_with(elements=[{"type": "x", "tile": [0, 0, 0]}]), "Element 1: id must be text"),
]


@pytest.mark.parametrize(("data", "problem"), REFUSED, ids=[str(i) for i in range(len(REFUSED))])
def test_a_map_that_breaks_the_shape_is_refused_naming_the_first_problem(data, problem):
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(data)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda d: d["tile_set"]["designs"]["t0"].update(image="../../etc/passwd"),
            "plain file name",
        ),
        (lambda d: d["tiles"][0].update(design="nope"), "design 'nope'"),
        (lambda d: d["tiles"][0].update(rotation=45), "rotation must be 0, 90, 180 or 270"),
        (lambda d: d["tiles"].append(dict(d["tiles"][0])), "is placed twice"),
        (lambda d: d["tiles"][0].update(level_up="up"), "level_up must be one of"),
        (lambda d: d["path"].update(count=-1), "count must be a whole number"),
        (
            lambda d: d["tiles"][0].update(index=list(range(65))),
            "index must be a list of at most 64",
        ),
        (lambda d: d["victims"].update(live=True), "live victims must be a whole number"),
    ],
)
def test_a_line_map_that_breaks_the_shape_is_refused_naming_the_first_problem(change, problem):
    doc = copy.deepcopy(line_doc())
    change(doc)
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(doc)


def test_a_file_that_is_not_json_or_too_large_is_refused_before_anything_is_built():
    with pytest.raises(MapFormatError, match="not valid JSON"):
        map_format.load_text("{")
    with pytest.raises(MapFormatError, match="not valid JSON"):
        map_format.load_text("[" * 100_000)
    with pytest.raises(MapFormatError, match="too large"):
        map_format.load_text(" " * (map_format.MAX_BYTES + 1))


def test_a_stored_definition_that_is_not_a_map_document_stands_for_an_empty_map_of_the_row():
    row = SimpleNamespace(
        definition={"cells": {"1,1,0": {"tile": {"checkpoint": True}}}, "width": 3},  # a CMS shape
        stage=SimpleNamespace(stage_type="maze"),
        name="Old",
        width=3,
        length=2,
        height=2,
        duration_seconds=300,
    )
    doc = map_model.load(row)
    assert (doc["league"], doc["name"], doc["duration"]) == ("maze", "Old", 300)
    assert doc["size"] == {"width": 3, "length": 2, "floors": 2}
    assert doc["elements"] == doc["walls"] == []
    row.definition = {}
    row.stage = SimpleNamespace(stage_type="line")
    assert map_model.load(row)["league"] == "line"


def test_the_line_path_lists_each_passage_with_the_items_of_its_tile_and_design():
    doc = line_doc()
    doc["tile_set"]["designs"]["t1"]["attrs"] = {"gap": 2}
    path = map_model.line_path(map_format.read(doc))
    assert [p["key"] for p in path] == ["0,0,0", "1,0,0", "2,0,0", "3,0,0", "4,0,0"]
    assert sorted(i["item"] for i in path[1]["items"]) == ["checkpoint", "gap"]
    assert {"item": "gap", "count": 2, "direction": 0} in path[1]["items"]


def test_the_exported_text_is_json_a_person_can_read():
    data = json.loads(map_format.export(maze_doc()))
    assert list(data)[:4] == ["format", "version", "league", "name"]
