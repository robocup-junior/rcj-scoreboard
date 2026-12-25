"""The map document ``rcj-rescue-map`` version 2 (``rescue/maps/format.py``): it round-trips, refuses
what breaks its shape with a sentence naming the first problem, embeds the element types it uses and
keeps what it does not know."""

import copy
import json
from types import SimpleNamespace

import pytest

from rescue.elements.schema import BUILTIN_TYPES, role_tiles
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.maps import grid
from rescue.maps import model as map_model
from rescue.maps.format import MapFormatError
from rescue.tests.maze_map_editor_helpers import _maze_map_document
from rescue.tests.views_helpers import _map_with_two_checkpoints


def maze_with(**changes):
    """An empty Maze map that embeds the Start type (the types the elements below name)."""
    start = seed_types("maze")["start"]
    return {
        **map_format.empty("maze", width=3, length=2, floors=2),
        "types": [*BUILTIN_TYPES.values(), start],
        **changes,
    }


def with_types(*ids, league="maze"):
    """The built-in types plus the seed types ``ids`` as a document's ``types``."""
    seeds = seed_types(league)
    return [*BUILTIN_TYPES.values(), *(seeds[i] for i in ids)]


@pytest.mark.sweep
@pytest.mark.parametrize(
    "make", [_map_with_two_checkpoints, _maze_map_document], ids=["line", "maze"]
)
def test_a_map_exports_and_imports_back_unchanged(make):
    doc = make()
    text = map_format.export(doc)
    again = map_format.load_text(text)
    assert again == doc
    assert map_format.export(again) == text  # and the file is the same text


@pytest.mark.sweep
def test_the_documents_of_the_two_leagues_say_what_they_hold():
    maze = _maze_map_document()
    assert (maze["league"], maze["version"], maze["league_type"]) == ("maze", 2, "standard")
    assert "start" not in maze and role_tiles(maze, "start") == [
        (0, 0, 0)
    ]  # the start is an element
    assert {"x": 1, "y": 0, "z": 0, "side": "west"} in maze["walls"]
    assert "tiles" not in maze and maze["holes"] == []
    line = _map_with_two_checkpoints()
    assert [(t["rotation"], t["mirror"]) for t in line["tiles"]] == [(0, False)] * 5
    assert sorted({e["type"] for e in line["elements"]}) == ["checkpoint", "zone_entrance"]
    # the path is worked out from the route, whatever the file says
    assert map_format.read({**line, "path": {"count": 99}})["path"] == line["path"]


@pytest.mark.sweep
def test_a_map_embeds_the_built_in_types_and_cannot_lose_them():
    doc = map_format.read(maze_with(types=[]))
    assert [t["id"] for t in doc["types"]] == ["floor_change"]
    fake = {**BUILTIN_TYPES["floor_change"], "name": "Elevator", "placement": "wall"}
    assert map_format.read(maze_with(types=[fake]))["types"][0] == BUILTIN_TYPES["floor_change"]


@pytest.mark.sweep
def test_a_version_1_file_is_refused_with_the_redraw_sentence():
    with pytest.raises(MapFormatError, match="older format; redraw it"):
        map_format.read({"format": "rcj-rescue-map", "version": 1, "league": "maze"})


@pytest.mark.sweep
def test_the_border_is_implicit_and_never_stored_and_it_runs_round_the_holes():
    doc = maze_with(
        holes=[[2, 1]],
        walls=[
            {"x": 0, "y": 0, "z": 0, "side": "west"},  # the border
            {"x": 2, "y": 0, "z": 0, "side": "north"},  # the border
            {"x": 1, "y": 1, "z": 0, "side": "north"},
            {"x": 2, "y": 1, "z": 0, "side": "west"},  # beside the hole
        ],
    )
    assert map_format.read(doc)["walls"] == [{"x": 1, "y": 1, "z": 0, "side": "north"}]


@pytest.mark.sweep
def test_a_map_is_the_same_whatever_order_its_walls_and_holes_come_in():
    walls = [{"x": x, "y": 1, "z": 0, "side": "west"} for x in (2, 1)]
    assert map_format.read(maze_with(walls=walls, holes=[[2, 0], [0, 0]])) == map_format.read(
        maze_with(walls=walls[::-1], holes=[[0, 0], [2, 0]])
    )


def test_nothing_may_sit_on_a_hole():
    element = {"id": "e", "type": "start", "tile": [1, 1, 1], "attrs": {}}
    with pytest.raises(MapFormatError, match="Element e is on a tile that is taken out"):
        map_format.read(maze_with(holes=[[1, 1]], elements=[element]))
    with pytest.raises(MapFormatError, match="Hole 1: x must be"):
        map_format.read(maze_with(holes=[[3, 0]]))


def floor_change(x, y, z, to, id_="fc"):
    return {"id": id_, "type": "floor_change", "tile": [x, y, z], "attrs": {"to": to}}


@pytest.mark.sweep
def test_a_floor_change_leads_to_another_floor_the_map_has_and_the_partner_is_derived():
    doc = map_format.read(maze_with(elements=[floor_change(1, 0, 0, 1)]))
    assert doc["elements"] == [floor_change(1, 0, 0, 1)]  # stored once, on the source floor
    assert grid.floor_links(doc) == {(1, 0, 0): 1, (1, 0, 1): 0}  # the partner is derived
    own = map_format.read(
        maze_with(elements=[floor_change(1, 0, 0, 1), floor_change(1, 0, 1, 0, "b")])
    )
    assert grid.floor_links(own) == {(1, 0, 0): 1, (1, 0, 1): 0}


@pytest.mark.parametrize(
    ("elements", "problem"),
    [
        ([floor_change(1, 0, 0, 2)], "leads to a floor this map does not have"),
        ([floor_change(1, 0, 0, 0)], "leads to its own floor"),
        # named as the builder names them: column, row and floor counted from 1
        ([floor_change(1, 0, 1, 1)], r"at \(2, 1, floor 2\) leads to its own floor"),
        ([floor_change(1, 0, 0, True)], "to must be a number in range"),
        ([floor_change(1, 0, 0, 1), floor_change(1, 0, 0, 1, "b")], "has two floor changes"),
    ],
)
def test_a_floor_change_that_cannot_be_is_refused(elements, problem):
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(maze_with(elements=elements))


def test_an_element_needs_its_type_in_the_maps_types_and_unknown_attributes_survive():
    element = {
        "id": "checkpoint@1,1,0#0",
        "type": "checkpoint",
        "tile": [1, 1, 0],
        "attrs": {"colour": "mauve", "turns": 3, "tags": ["a", "b"], "on": True},
    }
    with pytest.raises(MapFormatError, match="of type checkpoint, which the map does not list"):
        map_format.read(maze_with(elements=[element]))
    doc = map_format.read(maze_with(types=with_types("checkpoint"), elements=[element]))
    assert doc["elements"] == [element]


def victim(id_, type_, wall, attrs):
    return {"id": id_, "type": type_, "tile": [0, 0, 0], "wall": wall, "attrs": attrs}


@pytest.mark.parametrize(
    ("type_", "attrs", "problem"),
    [
        ("cognitive", {"rings": ["K", "K"]}, "rings must be 5 rings"),
        ("cognitive", {"rings": ["K", "R", "Y", "G", "Z"]}, "each one of K, R, Y, G, B"),
    ],
)
def test_the_attributes_of_a_placement_are_checked_against_the_fields_of_its_type(
    type_, attrs, problem
):
    doc = maze_with(types=with_types("cognitive"), elements=[victim("v", type_, "north", attrs)])
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(doc)


def test_a_type_with_a_choice_a_number_or_a_tick_field_checks_those_too():
    note = {
        "id": "note",
        "name": "Note",
        "placement": "icon",
        "fields": [
            {"key": "mood", "kind": "choice", "options": ["glad", "sad"]},
            {"key": "n", "kind": "number", "min": 1, "max": 3},
            {"key": "on", "kind": "tick"},
        ],
    }
    ok = {
        "id": "a",
        "type": "note",
        "tile": [0, 0, 0],
        "attrs": {"mood": "sad", "n": 2, "on": True},
    }
    assert map_format.read(maze_with(types=[note], elements=[ok]))["elements"] == [ok]
    for attrs, problem in (
        ({"mood": "grumpy"}, "mood must be one of glad, sad"),
        ({"n": 9}, "n must be a number in range"),
        ({"on": "yes"}, "on must be yes or no"),
    ):
        with pytest.raises(MapFormatError, match=problem):
            map_format.read(maze_with(types=[note], elements=[{**ok, "attrs": attrs}]))


def test_a_placement_has_the_wall_or_corner_its_type_says():
    wall = victim("w", "smiley", "north", {})
    assert map_format.read(maze_with(types=with_types("smiley"), elements=[wall]))["elements"] == [
        wall
    ]
    for element, problem in (
        ({**wall, "wall": None}, "wall must be one of north, east, south, west"),
        ({**wall, "wall": "up"}, "wall must be one of"),
    ):
        with pytest.raises(MapFormatError, match=problem):
            map_format.read(maze_with(types=with_types("smiley"), elements=[element]))
    mark = {"id": "m", "name": "Mark", "placement": "corner"}
    corner = {"id": "c", "type": "m", "tile": [0, 0, 0], "corner": "sw", "attrs": {}}
    assert map_format.read(maze_with(types=[mark], elements=[corner]))["elements"] == [corner]
    with pytest.raises(MapFormatError, match="corner must be one of ne, se, sw, nw"):
        map_format.read(maze_with(types=[mark], elements=[{**corner, "corner": "up"}]))


def test_types_are_checked_with_the_schemas_sentences():
    bad = {"id": "x", "name": "X", "placement": "floating"}
    with pytest.raises(MapFormatError, match="placement must be one of icon, fill, wall, corner"):
        map_format.read(maze_with(types=[bad]))
    twice = {**bad, "placement": "icon"}
    with pytest.raises(MapFormatError, match="x is listed twice"):
        map_format.read(maze_with(types=[twice, twice]))


def test_line_walls_may_go_on_any_edge_and_the_border_is_implicit():
    walls = [
        {"x": 1, "y": 1, "z": 0, "side": "north"},
        {"x": 3, "y": 0, "z": 0, "side": "west"},
        {"x": 0, "y": 1, "z": 0, "side": "west"},  # the map's border: dropped
    ]
    doc = map_format.read({**_map_with_two_checkpoints(), "walls": walls})
    assert doc["walls"] == [walls[1], walls[0]]


REFUSED = [
    ("not a dict", "not a map file of this site"),
    ({"format": "other"}, "not a map file of this site"),
    ({"format": "rcj-rescue-map", "version": 3}, "version 3; this site reads version 2"),
    # text is quoted and escaped: half of a surrogate pair would not fit the UTF-8 answer
    ({"format": "rcj-rescue-map", "version": "a\x00"}, r"version 'a\\x00'; this site"),
    ({"format": "rcj-rescue-map", "version": 2, "league": "soccer"}, "league must be line or maze"),
    (maze_with(size={"width": 0, "length": 2}), "width must be a whole number from 1 to 100"),
    (maze_with(size={"width": 3, "length": 2, "floors": 11}), "floors must be a whole number"),
    (maze_with(name="x" * 201), "name must be text of at most 200"),
    (maze_with(league_type="hard"), "league type must be standard or entry"),
    (maze_with(walls=[{"x": 0, "y": 5, "z": 0, "side": "north"}]), "Wall 1: y must be"),
    (maze_with(walls=[{"x": 0, "y": 1, "z": 0, "side": "east"}]), "Wall 1: side must be one of"),
    (
        maze_with(elements=[{"id": "a", "type": "x y", "tile": [0, 0, 0]}]),
        "type must be a plain word",
    ),
    (maze_with(elements=[{"id": "a", "type": "start", "tile": [0, 9, 0]}]), "Element a: y must be"),
    (maze_with(elements=[{"id": "a", "type": "start", "tile": [0, 0]}]), "must be a tile"),
    (
        maze_with(
            elements=[{"id": "a", "type": "start", "tile": [0, 0, 0], "attrs": {"n": {"a": 1}}}]
        ),
        "attribute n must be a plain value",
    ),
    (
        maze_with(elements=[{"id": "a", "type": "start", "tile": [0, 0, 0]}] * 2),
        "Element id a is used twice",
    ),
    (maze_with(elements=[{"type": "start", "tile": [0, 0, 0]}]), "Element 1: id must be text"),
    # what PostgreSQL refuses to store: a NUL and half of a surrogate pair
    (maze_with(name="a\x00b"), "name has a character that can't be stored"),
    (maze_with(name="\ud800"), "name has a character that can't be stored"),
    (
        maze_with(
            elements=[{"id": "a", "type": "start", "tile": [0, 0, 0], "attrs": {"n": "\ud800"}}]
        ),
        "attribute n must be a plain value",
    ),
]


@pytest.mark.parametrize(("data", "problem"), REFUSED, ids=[str(i) for i in range(len(REFUSED))])
def test_a_map_that_breaks_the_shape_is_refused_naming_the_first_problem(data, problem):
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(data)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda d: d["tiles"][0].update(design="nope"), "design 'nope'"),
        (lambda d: d["tiles"][0].update(design=[]), r"design \[\], which"),
        (lambda d: d["tiles"][0].update(rotation=45), "rotation must be 0, 90, 180 or 270"),
        (lambda d: d["tiles"].append(dict(d["tiles"][0])), "is placed twice"),
        (lambda d: d.update(holes=[[0, 0]]), "start tile is on a tile that is taken out"),
        (lambda d: d["victims"].update(live=True), "live victims must be a whole number"),
        (
            lambda d: d["tile_set"]["designs"]["t0"].update(role="middle"),
            "the role is normal, start or end",
        ),
        (
            lambda d: d["tile_set"]["designs"]["t0"].update(
                links=[{"input": "in_gap", "count": 100}]
            ),
            "use a whole number, 0 to 99",
        ),
        (
            lambda d: d["tile_set"]["designs"]["t0"].update(shapes=[{"kind": "blob"}]),
            "Design t0:",
        ),
        (
            lambda d: d["tile_set"]["designs"]["t0"].update(links=[{"input": "\x00"}]),
            "needs the id of a rule set input",
        ),
    ],
)
def test_a_line_map_that_breaks_the_shape_is_refused_naming_the_first_problem(change, problem):
    doc = copy.deepcopy(_map_with_two_checkpoints())
    change(doc)
    with pytest.raises(MapFormatError, match=problem):
        map_format.read(doc)


@pytest.mark.sweep
def test_a_design_keeps_its_links_role_and_derived_edges_and_a_drawing_its_paths():
    drawn = {
        "kind": "drawing",
        "role": "normal",
        "shapes": [
            {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]}
        ],
        "links": [{"input": "in_gap", "count": 2}],
    }
    doc = copy.deepcopy(_map_with_two_checkpoints())
    doc["tile_set"]["designs"]["d"] = drawn
    doc["tiles"][0]["design"] = "d"
    design = map_format.read(doc)["tile_set"]["designs"]["d"]
    assert design["edges"] == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]
    assert design["paths"] == {"east": "west", "west": "east"}
    assert design["links"] == [{"input": "in_gap", "count": 2}]
    assert map_format.read(map_format.read(doc)) == map_format.read(doc)


@pytest.mark.parametrize(
    "old",
    [
        {"kind": "picture", "image": "tile-0.png", "paths": {"west": "east", "east": "west"}},
        {"paths": {"west": "east", "east": "west"}},
    ],
    ids=["a picture", "no shapes"],
)
def test_an_older_designs_picture_and_paths_are_dropped_and_it_reads_as_an_empty_drawing(old):
    doc = copy.deepcopy(_map_with_two_checkpoints())
    doc["tile_set"]["designs"]["t0"] = old
    design = map_format.read(doc)["tile_set"]["designs"]["t0"]
    assert (design["kind"], design["shapes"], design["edges"], design["paths"]) == (
        "drawing",
        [],
        [],
        {},
    )
    assert "image" not in design
    doc["tile_set"]["designs"]["t0"] = {**old, "kind": "photo"}
    with pytest.raises(MapFormatError, match="the kind is drawing"):
        map_format.read(doc)


def test_a_file_that_is_not_json_or_too_large_is_refused_before_anything_is_built():
    with pytest.raises(MapFormatError, match="not valid JSON"):
        map_format.load_text("{")
    with pytest.raises(MapFormatError, match="not valid JSON"):
        map_format.load_text("[" * 100_000)
    with pytest.raises(MapFormatError, match="too large"):
        map_format.load_text(" " * (map_format.MAX_BYTES + 1))


@pytest.mark.sweep
def test_a_stored_definition_that_is_not_a_map_document_stands_for_an_empty_map_of_the_row():
    row = SimpleNamespace(
        definition={"cells": {"1,1,0": {"tile": {"checkpoint": True}}}, "width": 3},  # a CMS shape
        stage=SimpleNamespace(stage_type="maze"),
        name="Old",
        width=3,
        length=2,
        height=2,
    )
    doc = map_model.load(row)
    assert (doc["league"], doc["name"]) == ("maze", "Old")
    assert doc["size"] == {"width": 3, "length": 2, "floors": 2}
    assert doc["elements"] == doc["walls"] == []
    row.definition = {}
    row.stage = SimpleNamespace(stage_type="line")
    assert map_model.load(row)["league"] == "line"


@pytest.mark.sweep
def test_the_line_path_lists_each_passage_with_the_items_of_its_tile_and_design():
    doc = _map_with_two_checkpoints()
    doc["tile_set"]["designs"]["t1"]["links"] = [{"input": "in_gap", "count": 2}]
    path = map_model.line_path(map_format.read(doc))
    assert [p["key"] for p in path] == ["0,0,0", "1,0,0", "2,0,0", "3,0,0", "4,0,0"]
    assert sorted(i["item"] for i in path[1]["items"]) == ["checkpoint", "gap"]
    gap = next(i for i in path[1]["items"] if i["item"] == "gap")
    assert (gap["input"], gap["type"], gap["count"], gap["direction"]) == ("in_gap", None, 2, 0)


@pytest.mark.sweep
def test_the_exported_text_is_json_a_person_can_read():
    data = json.loads(map_format.export(_maze_map_document()))
    assert list(data)[:4] == ["format", "version", "league", "name"]
