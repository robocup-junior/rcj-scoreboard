"""Placing on a map document (``rescue/maps/maze_placement.py``): walls and the border (holes too),
element types and elements, floor changes, the start tile. The cases are in
``fixtures/maze_placement.json`` for the editor core's browser twin to answer the same way."""

import copy
import json
from pathlib import Path

import pytest

from rescue.maps import maze_placement as placement
from rescue.maps.elements import PlacementError

CASES = json.loads((Path(__file__).parent / "fixtures" / "maze_placement.json").read_text("utf-8"))[
    "cases"
]
OPS = {
    "place": placement.place,
    "remove": placement.remove,
    "set_start": placement.set_start,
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
