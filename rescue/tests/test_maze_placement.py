"""Placing on a map document (``rescue/maps/maze_placement.py``): walls and the border (holes too),
element types and elements (the start is one, with a role), floor changes. The cases are in
``fixtures/maze_placement.json`` for the editor core's browser twin to answer the same way."""

import pytest

from rescue.elements.schema import role_tiles
from rescue.maps import maze_placement as placement
from rescue.tests import fixture_io
from rescue.tests.maze_map_editor_helpers import maze_document

CASES = fixture_io.load("maze_placement")["cases"]
OPS = fixture_io.maze_ops()


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_placing_on_a_maze_document(case):
    fixture_io.check_placement_case(case, OPS)


def test_a_map_has_one_start_whichever_type_carries_the_role():
    doc = maze_document()  # the Start type's element at (0, 0, 0)
    placement.add_type(
        doc,
        {"id": "home", "name": "Home", "placement": "icon", "role": "start", "colour": "#123456"},
    )
    placement.place(doc, "home", [1, 0, 0])
    assert role_tiles(doc, "start") == [(1, 0, 0)]
    assert [e["type"] for e in doc["elements"]] == ["home"]
