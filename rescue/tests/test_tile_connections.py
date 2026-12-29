"""Edge points of a drawn tile: where its line meets the tile's edges, what joins inside the tile,
how the points turn with rotation and mirror, whether neighbours meet, and the rules for start and
end tiles.

The drawings are hand-made in the tile's millimetres (300 square, y down): the four side midpoints
are west (0, 150), north (150, 0), east (300, 150) and south (150, 300).
"""

import pytest

from rescue.maps.tile_library import connections


def line(*points, kind="line", colour="#000000", width=15):
    return {"kind": kind, "colour": colour, "width": width, "points": [list(p) for p in points]}


def marker(x, y, angle):
    return {"kind": "marker", "colour": "#00a551", "points": [[x, y]], "angle": angle}


def area(*points, colour="#00a551"):
    return {"kind": "area", "colour": colour, "width": 0, "points": [list(p) for p in points]}


def design(*shapes, role="normal"):
    return {"kind": "drawing", "role": role, "shapes": list(shapes)}


def pts(*pairs):
    return [{"side": s, "at": at} for s, at in pairs]


ACROSS = line((0, 150), (300, 150))
DOWN = line((150, 0), (150, 300))
STEM = line((150, 300), (150, 150))
PLUS = (ACROSS, DOWN)
TEE = (ACROSS, STEM)  # west, east and south
START_BOX = area((120, 120), (180, 120), (180, 180), (120, 180))
# Heading right on the west branch: a marker above the line is on the robot's left.
WEST_BRANCH_ABOVE = marker(110, 130, 0)
WEST_BRANCH_BELOW = marker(110, 170, 0)

# --- edge points --------------------------------------------------------------------------------


# --- what joins ---------------------------------------------------------------------------------


def test_the_gaps_ends_must_be_close_enough_to_be_one_gap():
    far = design(line((0, 150), (20, 150)), line((280, 150), (300, 150)))
    assert connections.design_connections(far) == []
    assert len(connections.check_design(far)) == 2


def test_gaps_pair_the_ends_that_face_each_other_not_the_nearest_ones():
    """The committee's gap tiles: a dash between two gaps, a gap 22 cm wide, and four stubs round a cross."""
    dashes = design(
        line((0, 150), (40, 150)), line((110, 150), (190, 150)), line((260, 150), (300, 150))
    )
    assert connections.design_paths(dashes) == {"left": "right", "right": "left"}
    assert connections.check_design(dashes) == []
    wide = design(line((0, 150), (40, 150)), line((260, 150), (300, 150)))
    assert connections.design_paths(wide) == {"left": "right", "right": "left"}
    cross = design(
        line((0, 150), (40, 150)),
        line((260, 150), (300, 150)),
        line((150, 0), (150, 40)),
        line((150, 260), (150, 300)),
    )
    assert connections.design_paths(cross) == {
        "left": "right",
        "right": "left",
        "top": "bottom",
        "bottom": "top",
    }
    assert connections.check_design(cross) == []
    # two ends that do not point at each other are no gap
    sideways = design(line((0, 150), (40, 150)), line((150, 0), (150, 40)))
    assert connections.design_connections(sideways) == []
    assert len(connections.check_design(sideways)) == 2


def test_a_marker_that_is_not_beside_a_branch_is_ignored():
    stray = marker(250, 40, 0)  # far from the line, and a heading no branch is entered by here
    assert connections.design_paths(design(*PLUS, stray)) == connections.design_paths(design(*PLUS))


# --- rotation and mirror ------------------------------------------------------------------------

CORNER = design(line((0, 100), (100, 100), (100, 0), kind="polyline"))  # west 100, north 100


def test_a_turned_tile_turns_its_connections_and_routes_with_it():
    tile = design(line((0, 100), (300, 200)))
    assert connections.turned_connections(tile, 90, False) == [pts(("north", 200), ("south", 100))]
    routes = {
        (tuple(r["enter"].values()), tuple(r["exit"].values()))
        for r in connections.turned_routes(tile, 90, False)
    }
    assert routes == {(("north", 200), ("south", 100)), (("south", 100), ("north", 200))}


def test_a_tile_only_turns_in_quarter_turns():
    with pytest.raises(ValueError, match="90"):
        connections.turned(CORNER, 45, False)


# --- neighbours ---------------------------------------------------------------------------------


def test_a_mirrored_neighbour_meets_the_points_it_has_after_the_mirror():
    low = design(line((0, 50), (300, 250)))  # west 50, east 250
    assert not connections.neighbours_match(low, 0, False, low, 0, False, "east")
    assert connections.neighbours_match(low, 0, False, low, 0, True, "east")  # its west is now 250


# --- the rules for a design ---------------------------------------------------------------------


def test_a_bad_role_is_one_problem():
    assert connections.check_design(design(ACROSS, role="goal")) == [
        "The role is normal, start or end."
    ]
