"""Neighbouring Line tiles meet at the same edge points, after rotation and mirror
(``rescue.maps.tile_library.connections.neighbours_match``) and the pairs of a map that do not
(``path_checks.mismatched_pairs``, the Checks card's "tiles don't meet"). The tile pairs
(turned and mirrored) are made by the browser parity test; ``neighbours_match`` itself is tested in
``test_tile_connections.py``. The documents are in ``fixtures/line_neighbours.json``."""

import pytest

from rescue.maps import path_checks
from rescue.rules.layout.check import MUST
from rescue.tests import fixture_io
from rescue.tests.line_map_helpers import line_doc

FIXTURE = fixture_io.load("line_neighbours")


@pytest.mark.sweep
def test_the_pairs_of_a_map_that_do_not_meet():
    for case in FIXTURE["docs"]:
        found = [[list(a), list(b), s] for a, b, s in path_checks.mismatched_pairs(case["doc"])]
        assert found == case["mismatches"]


def test_tiles_that_do_not_meet_are_a_must_fix_naming_both():
    doc = line_doc(
        ["h* wn", ". ."]
    )  # the curve's west end meets, but a plain tile below has no line
    assert not [p for p in path_checks.line_path_problems(doc) if p.code == "tile-mismatch"]
    doc = line_doc(["h* v goal"])  # a vertical tile between two horizontal ones
    found = [p for p in path_checks.line_path_problems(doc) if p.code == "tile-mismatch"]
    assert [p.tiles for p in found] == [("0,0,0", "1,0,0"), ("1,0,0", "2,0,0")]
    assert {p.level for p in found} == {MUST}
