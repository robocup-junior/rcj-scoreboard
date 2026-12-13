"""Edge points of a drawn tile: where its line meets the tile's edges, what joins inside the tile,
how the points turn with rotation and mirror, whether neighbours meet, and the rules for start and
end tiles.

The drawings are hand-made in the tile's millimetres (300 square, y down): the four side midpoints
are west (0, 150), north (150, 0), east (300, 150) and south (150, 300).
"""

from types import SimpleNamespace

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


@pytest.mark.parametrize(
    "shapes, edges",
    [
        ((ACROSS,), pts(("east", 150), ("west", 150))),
        # a polyline's corner at the border counts, the end inside the tile does not
        (
            (line((0, 150), (150, 150), (150, 0), kind="polyline"),),
            pts(("north", 150), ("west", 150)),
        ),
        # a quarter circle from the west midpoint to the south midpoint: only its two ends
        (
            (line((0, 150), (44, 256), (150, 300), kind="arc"),),
            pts(("south", 150), ("west", 150)),
        ),
        # lines may leave an edge anywhere, not only in the middle
        ((line((0, 100), (300, 200)),), pts(("east", 200), ("west", 100))),
        # half a millimetre off the border is on it; three millimetres is not
        ((line((0.5, 150), (299.5, 150)),), pts(("east", 150), ("west", 150))),
        ((line((3, 150), (297, 150)),), []),
        # a white line is only paint, a filled area is not a line
        ((line((0, 150), (300, 150), colour="#ffffff"), START_BOX), []),
        # two shapes ending at the same point are one point
        ((line((0, 150), (150, 150)), line((0, 150), (0, 50))), pts(("west", 50), ("west", 150))),
        # a T and a +
        (TEE, pts(("east", 150), ("south", 150), ("west", 150))),
        (PLUS, pts(("north", 150), ("east", 150), ("south", 150), ("west", 150))),
        # a gap: both halves reach their edge
        (
            (line((0, 150), (130, 150)), line((170, 150), (300, 150))),
            pts(("east", 150), ("west", 150)),
        ),
    ],
)
def test_the_edge_points_are_where_a_line_meets_the_tiles_border(shapes, edges):
    assert connections.design_edges(design(*shapes)) == edges


def test_a_picture_has_edge_points_at_the_middles_of_the_sides_its_paths_use():
    picture = {"kind": "picture", "paths": {"left": "bottom", "bottom": "left", "top": "top"}}
    assert connections.design_edges(picture) == pts(("north", 150), ("south", 150), ("west", 150))


# --- what joins ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "shapes, joined",
    [
        ((ACROSS,), [(("east", 150), ("west", 150))]),
        # two tracks that do not touch are two connections
        (
            (line((0, 150), (150, 0)), line((300, 150), (150, 300))),
            [(("north", 150), ("west", 150)), (("east", 150), ("south", 150))],
        ),
        # a gap joins the two edge points across the missing line
        (
            (line((0, 150), (130, 150)), line((170, 150), (300, 150))),
            [(("east", 150), ("west", 150))],
        ),
        # a T joins its three points to each other; a + its four
        (
            TEE,
            [
                (("east", 150), ("south", 150)),
                (("east", 150), ("west", 150)),
                (("south", 150), ("west", 150)),
            ],
        ),
        ((line((0, 150), (130, 150)),), []),
    ],
)
def test_the_edge_points_of_one_track_and_of_a_gap_are_joined(shapes, joined):
    got = [
        tuple((p["side"], p["at"]) for p in pair)
        for pair in connections.design_connections(design(*shapes))
    ]
    assert got == joined


def test_a_plus_joins_all_four_points_in_six_pairs():
    assert len(connections.design_connections(design(*PLUS))) == 6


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


def test_a_loop_with_a_gap_in_it_is_not_a_loose_end():
    loop = design(
        line((0, 150), (100, 150)),
        line((100, 150), (200, 150)),
        line((200, 150), (300, 150)),
        line((100, 150), (100, 250), (140, 250), kind="polyline"),
        line((200, 150), (200, 250), (160, 250), kind="polyline"),
    )
    assert connections.check_design(loop) == []
    assert connections.design_edges(loop) == pts(("east", 150), ("west", 150))


def test_a_picture_with_three_sides_is_an_intersection_and_with_two_a_pair():
    three = {"kind": "picture", "paths": {"left": "right", "right": "top", "top": "right"}}
    assert len(connections.design_connections(three)) == 3
    two = {"kind": "picture", "paths": {"left": "right", "right": "left"}}
    assert len(connections.design_connections(two)) == 1
    assert connections.design_connections({"kind": "picture", "paths": {}}) == []


@pytest.mark.parametrize(
    "shapes, paths",
    [
        ((ACROSS,), {"left": "right", "right": "left"}),
        # a gap goes straight across, the line that stops inside joins nothing
        (
            (line((0, 150), (130, 150)), line((170, 150), (300, 150))),
            {"left": "right", "right": "left"},
        ),
        ((line((0, 150), (130, 150)),), {}),
        # no marker: straight ahead, and nothing from the stem of a T
        (TEE, {"left": "right", "right": "left"}),
        (PLUS, {"left": "right", "top": "bottom", "right": "left", "bottom": "top"}),
        # a marker on the robot's left (above the line, heading right) turns it left
        (
            (*PLUS, WEST_BRANCH_ABOVE),
            {"left": "top", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        (
            (*PLUS, WEST_BRANCH_BELOW),
            {"left": "bottom", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        # two markers before the intersection: a dead end, the robot turns round
        (
            (*PLUS, WEST_BRANCH_ABOVE, WEST_BRANCH_BELOW),
            {"left": "left", "top": "bottom", "right": "left", "bottom": "top"},
        ),
        # the stem of the T needs a marker: heading up, a marker right of the line turns right
        ((*TEE, marker(170, 250, 270)), {"left": "right", "right": "left", "bottom": "right"}),
        # a turn towards a side the T does not have: the line ends
        ((*TEE, marker(130, 250, 270)), {"left": "right", "right": "left", "bottom": "left"}),
    ],
)
def test_an_intersection_goes_straight_unless_a_marker_turns_or_turns_it_round(shapes, paths):
    assert connections.design_paths(design(*shapes)) == paths


def test_the_routes_name_the_edge_point_a_robot_leaves_by():
    routes = connections.design_routes(design(*PLUS, WEST_BRANCH_ABOVE))
    leaving = {(r["enter"]["side"], r["exit"]["side"]) for r in routes}
    assert ("west", "north") in leaving and ("east", "west") in leaving
    assert all(r["exit"]["at"] == 150 for r in routes)


def test_a_marker_that_is_not_beside_a_branch_is_ignored():
    stray = marker(250, 40, 0)  # far from the line, and a heading no branch is entered by here
    assert connections.design_paths(design(*PLUS, stray)) == connections.design_paths(design(*PLUS))


def test_a_picture_gives_its_stored_paths_and_routes_at_the_side_middles():
    picture = {"kind": "picture", "paths": {"left": "right", "right": "left", "top": "left"}}
    assert connections.design_paths(picture) == picture["paths"]
    assert {
        (r["enter"]["side"], r["exit"]["side"]) for r in connections.design_routes(picture)
    } == {("west", "east"), ("east", "west"), ("north", "west")}


def test_joins_are_read_as_words():
    assert connections.describe(design(ACROSS)) == "Connects left and right"
    assert connections.describe(design(*TEE)) == "Connects left, right and bottom"
    assert connections.describe(design()) == "Joins no edges"
    two_left = design(line((0, 100), (0, 200)))  # both ends on the same side
    assert connections.describe(two_left) == "Connects left 100 mm and left 200 mm"


# --- rotation and mirror ------------------------------------------------------------------------

CORNER = design(line((0, 100), (100, 100), (100, 0), kind="polyline"))  # west 100, north 100


@pytest.mark.parametrize(
    "rotation, mirror, expected",
    [
        (0, False, pts(("north", 100), ("west", 100))),
        (90, False, pts(("north", 200), ("east", 100))),  # turned clockwise
        (180, False, pts(("east", 200), ("south", 200))),
        (270, False, pts(("south", 100), ("west", 200))),
        (0, True, pts(("north", 200), ("east", 100))),  # left to right first
        (90, True, pts(("east", 200), ("south", 200))),
    ],
)
def test_points_turn_clockwise_after_mirroring_left_to_right(rotation, mirror, expected):
    assert connections.turned(CORNER, rotation, mirror) == expected


def test_four_quarter_turns_are_the_identity_and_two_mirrors_too():
    edges = connections.design_edges(CORNER)
    once = [connections.turn_point(p, 90) for p in edges]
    full = once
    for _ in range(3):
        full = [connections.turn_point(p, 90) for p in full]
    assert sorted(full, key=connections._key) == edges
    mirrored = [connections.turn_point(connections.turn_point(p, 0, True), 0, True) for p in edges]
    assert mirrored == edges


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


def test_neighbours_meet_when_their_points_on_the_touching_sides_coincide():
    straight = design(ACROSS)
    assert connections.neighbours_match(straight, 0, False, straight, 0, False, "east")
    assert connections.neighbours_match(straight, 0, False, straight, 0, False, "west")
    # one tile turned: its line now runs north to south, so the east side has no point
    assert not connections.neighbours_match(straight, 0, False, straight, 90, False, "east")
    assert connections.neighbours_match(straight, 90, False, straight, 90, False, "south")


def test_points_within_a_millimetre_coincide_and_a_millimetre_and_a_half_does_not():
    a = design(line((0, 150), (300, 150)))
    near = design(line((0, 150.9), (300, 150)))
    off = design(line((0, 151.5), (300, 150)))
    assert connections.neighbours_match(a, 0, False, near, 0, False, "east")
    assert not connections.neighbours_match(a, 0, False, off, 0, False, "east")


def test_two_sides_without_points_match_and_one_with_and_one_without_do_not():
    across = design(ACROSS)  # no point on its north or south side
    assert connections.neighbours_match(CORNER, 0, False, across, 0, False, "south")  # none, none
    assert not connections.neighbours_match(
        CORNER, 0, False, across, 0, False, "north"
    )  # 100, none


def test_a_mirrored_neighbour_meets_the_points_it_has_after_the_mirror():
    low = design(line((0, 50), (300, 250)))  # west 50, east 250
    assert not connections.neighbours_match(low, 0, False, low, 0, False, "east")
    assert connections.neighbours_match(low, 0, False, low, 0, True, "east")  # its west is now 250


# --- the rules for a design ---------------------------------------------------------------------


def test_a_normal_tile_whose_line_stops_inside_the_tile_is_reported_with_where():
    (problem,) = connections.check_design(design(line((0, 150), (130, 150))))
    assert "130 mm from the left and 150 mm from the top" in problem


@pytest.mark.parametrize(
    "shapes",
    [
        (ACROSS,),
        (),  # a blank tile has no line to end
        PLUS,
        # a gap's two stopped ends are not a problem
        (line((0, 150), (130, 150)), line((170, 150), (300, 150))),
        # a line that ends on another line is a T, not an end
        TEE,
    ],
)
def test_a_normal_tile_with_no_loose_ends_has_no_problems(shapes):
    assert connections.check_design(design(*shapes)) == []


ONE_CONNECTION_ROLES = ["start", "end", "zone_entrance", "zone_exit"]


@pytest.mark.parametrize("role", ONE_CONNECTION_ROLES)
def test_every_role_but_normal_has_exactly_one_connection_and_a_coloured_shape(role):
    one = (line((150, 150), (300, 150)), START_BOX)
    assert connections.check_design(design(*one, role=role)) == []
    (many,) = connections.check_design(design(ACROSS, START_BOX, role=role))
    assert "exactly one connection" in many and "2 edge points" in many
    (plain,) = connections.check_design(design(line((150, 150), (300, 150)), role=role))
    assert "look different" in plain


def test_a_zone_role_is_named_in_the_sentences_in_words():
    (many,) = connections.check_design(design(ACROSS, START_BOX, role="zone_entrance"))
    assert many.startswith("The evacuation zone entrance tile has exactly one connection")


def test_a_start_or_end_tile_has_exactly_one_connection_and_a_coloured_shape():
    one = (line((150, 150), (300, 150)), START_BOX)
    assert connections.check_design(design(*one, role="start")) == []
    assert connections.check_design(design(*one, role="end")) == []
    # two edge points: not one connection
    (many,) = connections.check_design(design(ACROSS, START_BOX, role="start"))
    assert "exactly one connection" in many and "2 edge points" in many
    (none,) = connections.check_design(design(START_BOX, role="end"))
    assert "0 edge points" in none
    # it must look different from a normal tile
    (plain,) = connections.check_design(design(line((150, 150), (300, 150)), role="start"))
    assert "look different" in plain
    # a white or black shape does not make it look different
    white = area((120, 120), (180, 120), (180, 180), colour="#ffffff")
    assert connections.check_design(design(line((150, 150), (300, 150)), white, role="end"))


def test_a_bad_role_is_one_problem_and_a_picture_is_not_checked():
    assert connections.check_design(design(ACROSS, role="goal")) == [
        "The role is normal, start, end, zone entrance or zone exit."
    ]
    assert (
        connections.check_design({"kind": "picture", "paths": {"left": "left"}, "role": "start"})
        == []
    )


def test_a_design_row_is_read_like_its_dict():
    row = SimpleNamespace(kind="drawing", role="normal", shapes=[ACROSS], paths={})
    assert connections.design_edges(row) == connections.design_edges(design(ACROSS))
    assert connections.check_design(row) == []
