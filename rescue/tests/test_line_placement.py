"""Placing on a Line map document. The cases are shared with the browser's twin
(``static/js/rescue_line_model.js``, run in ``tests/browser/test_rescue_line_builder.py``)."""

import copy
import json
from pathlib import Path

import pytest

from rescue.maps import line_placement as placement
from rescue.maps.elements import PlacementError
from rescue.rules.layout.element_types import standard_types

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "line_placement.json").read_text("utf-8")
)
TYPES = standard_types("line")
OPS = {
    "place_tile": lambda d, *a: placement.place_tile(d, FIXTURE["palette"], *a),
    "rotate_tile": placement.rotate_tile,
    "remove_tile": placement.remove_tile,
    "set_start": placement.set_start,
    "clear_start": placement.clear_start,
    "set_level": placement.set_level,
    "place_element": lambda d, *a: placement.place_element(d, TYPES, *a),
    "remove_element": lambda d, *a: placement.remove_element(d, TYPES, *a),
    "set_wall": placement.set_wall,
}


def _canon(part):
    return (
        sorted(part, key=lambda e: json.dumps(e, sort_keys=True))
        if isinstance(part, list)
        else part
    )


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda c: c["name"])
def test_placing_on_a_line_document(case):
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
