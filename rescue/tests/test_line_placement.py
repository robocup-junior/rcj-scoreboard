"""Placing on a Line map document (``rescue/maps/line_placement.py``): tiles from the tile set, turn
and mirror, elements, the start tile, the evacuation zone's walls. The cases are in
``fixtures/line_placement.json`` for the editor core's browser twin to answer the same way."""

import pytest

from rescue.tests import fixture_io

FIXTURE = fixture_io.load("line_placement")
OPS = fixture_io.line_ops(FIXTURE["palette"])


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda c: c["name"])
def test_placing_on_a_line_document(case):
    fixture_io.check_placement_case(case, OPS)
