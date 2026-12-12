"""Which sides of a drawn tile its line joins, and where an intersection's markers send the robot.

The drawings are hand-made in the tile's millimetres (300 square, y down): the four side midpoints
are left (0, 150), top (150, 0), right (300, 150) and bottom (150, 300).
"""

from types import SimpleNamespace

import pytest

from rescue.maps.tile_library import connections, drawing


def line(*points, kind="line"):
    return {"kind": kind, "width": 15, "points": [list(p) for p in points]}


def marker(x, y, angle):
    return {"kind": "marker", "points": [[x, y]], "angle": angle}


def design(*strokes):
    return {"kind": "drawing", "drawing": {"size_mm": 300, "strokes": list(strokes)}}


ACROSS = line((0, 150), (300, 150))
DOWN = line((150, 0), (150, 300))
STEM = line((150, 300), (150, 150))
PLUS = (ACROSS, DOWN)
TEE = (ACROSS, STEM)  # left, right and bottom
# Heading right on the left branch: a marker above the line is on the robot's left.
LEFT_BRANCH_ABOVE = marker(110, 130, 0)
LEFT_BRANCH_BELOW = marker(110, 170, 0)


@pytest.mark.parametrize(
    "strokes, paths",
    [
        ((ACROSS,), {"left": "right", "right": "left"}),
        ((line((0, 150), (150, 150), (150, 0), kind="polyline"),), {"left": "top", "top": "left"}),
        # a quarter circle from the left midpoint to the bottom midpoint
        (
            (line((0, 150), (44, 256), (150, 300), kind="arc"),),
            {"left": "bottom", "bottom": "left"},
        ),
        # two tracks that do not touch: both are joined on their own
        (
            (line((0, 150), (150, 0)), line((300, 150), (150, 300))),
            {"left": "top", "top": "left", "right": "bottom", "bottom": "right"},
        ),
        # a gap: the line stops short of the middle on each side and goes straight across
        (
            (line((0, 150), (130, 150)), line((170, 150), (300, 150))),
            {"left": "right", "right": "left"},
        ),
        # a line that ends inside the tile joins nothing
        ((line((0, 150), (130, 150)),), {}),
        # 6 mm off the midpoint still touches the side; 8 mm does not
        ((line((0, 156), (300, 144)),), {"left": "right", "right": "left"}),
        ((line((0, 158), (300, 158)),), {}),
    ],
)
def test_the_sides_a_track_touches_are_the_sides_it_joins(strokes, paths):
    assert connections.design_paths(design(*strokes)) == paths


@pytest.mark.parametrize(
    "strokes, paths",
    [
        # no marker: straight ahead, and nothing from the stem of a T
        (TEE, {"left": "right", "right": "left"}),
        (PLUS, {"left": "right", "top": "bottom", "right": "left", "bottom": "top"}),
        # a marker on the robot's left (above the line, heading right) turns it left
        (
            (*PLUS, LEFT_BRANCH_ABOVE),
            {"left": "top", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        (
            (*PLUS, LEFT_BRANCH_BELOW),
            {"left": "bottom", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        # two markers before the intersection: a dead end, the robot turns round
        (
            (*PLUS, LEFT_BRANCH_ABOVE, LEFT_BRANCH_BELOW),
            {"left": "left", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        # the stem of the T needs a marker: heading up, a marker right of the line turns right
        ((*TEE, marker(170, 250, 270)), {"left": "right", "right": "left", "bottom": "right"}),
        # a turn towards a side the T does not have: the line ends
        ((*TEE, marker(130, 250, 270)), {"left": "right", "right": "left", "bottom": "left"}),
    ],
)
def test_an_intersection_goes_straight_unless_a_marker_turns_or_turns_it_round(strokes, paths):
    assert connections.design_paths(design(*strokes)) == paths


def test_a_marker_that_is_not_beside_a_branch_is_ignored():
    stray = marker(250, 40, 0)  # far from the line, and a heading no branch is entered by here
    assert connections.design_paths(design(*PLUS, stray)) == connections.design_paths(design(*PLUS))


def test_junction_info_lists_the_branches_and_markers_of_each_intersection():
    (junction,) = connections.junction_info(design(*TEE, LEFT_BRANCH_ABOVE))
    assert junction["branches"] == ["left", "right", "bottom"]
    assert junction["markers"] == [{"entry": "left", "turn": "left", "point": [110, 130]}]
    assert junction["exits"] == {"right": "left"}
    assert connections.junction_info(design(ACROSS)) == []
    (cross,) = connections.junction_info(design(*PLUS))  # two lines that cross are one intersection
    assert cross["branches"] == ["left", "top", "right", "bottom"]


def test_a_picture_design_gives_its_stored_paths_and_its_branches():
    picture = SimpleNamespace(
        kind="image",
        paths={"left": "right", "right": "left", "top": "left"},
        attrs={"intersection": 1},
    )
    assert connections.design_paths(picture) == picture.paths
    (junction,) = connections.junction_info(picture)
    assert junction["branches"] == ["left", "top", "right"]


def test_joins_are_read_as_words():
    assert connections.describe({"left": "right", "right": "left"}) == "left-right"
    assert (
        connections.describe({"top": "bottom", "bottom": "top", "left": "left"})
        == "top-bottom, left → back"
    )
    assert connections.describe({}) == "none"


def test_a_marker_is_canonicalized_and_drawn_green():
    data = {
        "size_mm": 300,
        "strokes": [{"kind": "marker", "points": [[10.123, 20]], "angle": 90.0}],
    }
    out = drawing.canonicalize(data)
    assert out["strokes"] == [{"kind": "marker", "points": [[10.12, 20]], "angle": 90}]
    assert 'fill="#00a551"' in drawing.to_svg(out)


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "marker", "points": [[1, 1], [2, 2]], "angle": 0},
        {"kind": "marker", "points": [[1, 1]], "angle": 45},
        {"kind": "marker", "points": [[1, 1]]},
        {"kind": "marker", "points": [[301, 1]], "angle": 0},
    ],
)
def test_a_bad_marker_is_refused(bad):
    with pytest.raises(drawing.DrawingError):
        drawing.canonicalize({"size_mm": 300, "strokes": [bad]})


def test_a_drawing_holds_at_most_sixteen_markers():
    data = {"size_mm": 300, "strokes": [marker(10, 10, 0)] * (drawing.MAX_MARKERS + 1)}
    with pytest.raises(drawing.DrawingError, match="markers"):
        drawing.canonicalize(data)
