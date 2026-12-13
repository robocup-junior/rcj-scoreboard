"""Placing on a map document (``rescue/maps/maze_placement.py``): walls and the border (holes too),
element types and elements (the start is one, with a role), floor changes. The cases are in
``fixtures/maze_placement.json`` for the editor core's browser twin to answer the same way."""

import copy
import json
from pathlib import Path

import pytest

from rescue.elements.schema import role_tiles
from rescue.maps import maze_placement as placement
from rescue.maps.elements import PlacementError
from rescue.tests.maze_map_editor_helpers import maze_document

CASES = json.loads((Path(__file__).parent / "fixtures" / "maze_placement.json").read_text("utf-8"))[
    "cases"
]
OPS = {
    "place": placement.place,
    "remove": placement.remove,
    "set_floor_change": placement.set_floor_change,
    "set_wall": placement.set_wall,
}


def _canon(part):
    return (
        sorted(part, key=lambda e: e.get("id", json.dumps(e, sort_keys=True)))
        if isinstance(part, list)
        else part
    )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_placing_on_a_maze_document(case):
    doc = copy.deepcopy(case["doc"])
    expect = case["expect"]
    if "error" in expect:
        with pytest.raises(PlacementError) as refused:
            OPS[case["op"]](doc, *case["args"])
        assert str(refused.value) == expect["error"]
        return
    OPS[case["op"]](doc, *case["args"])
    for key, wanted in expect["doc"].items():
        assert _canon(doc[key]) == _canon(wanted), key


def test_a_map_has_one_start_whichever_type_carries_the_role():
    doc = maze_document()  # the Start type's element at (0, 0, 0)
    placement.add_type(
        doc,
        {"id": "home", "name": "Home", "placement": "icon", "role": "start", "colour": "#123456"},
    )
    placement.place(doc, "home", [1, 0, 0])
    assert role_tiles(doc, "start") == [(1, 0, 0)]
    assert [e["type"] for e in doc["elements"]] == ["home"]
