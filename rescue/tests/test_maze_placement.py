"""Placing on a Maze map document. The cases are shared with the browser's twin
(``static/js/rescue_map_model.js``, run in ``tests/browser/test_rescue_map_builder.py``)."""

import copy
import json
from pathlib import Path

import pytest

from rescue.maps import maze_placement as placement
from rescue.maps.elements import PlacementError
from rescue.rules.layout.element_types import standard_types

CASES = json.loads((Path(__file__).parent / "fixtures" / "maze_placement.json").read_text("utf-8"))[
    "cases"
]
TYPES = standard_types("maze")
OPS = {
    "place": lambda d, *a: placement.place(d, TYPES, *a),
    "remove": lambda d, *a: placement.remove(d, TYPES, *a),
    "set_start": lambda d, *a: placement.set_start(d, TYPES, *a),
    "set_stairs": placement.set_stairs,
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
