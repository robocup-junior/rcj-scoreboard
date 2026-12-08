"""Today's rules built from the generic nodes, as the design lists them, with hand-computed scores."""

import pytest

from rescue.rules.graph import dryrun
from rescue.rules.graph.check import check, errors
from rescue.rules.graph.evaluate import evaluate
from rescue.tests.graph_builder import GraphBuilder


def num(b, node_id, value):
    return b.add(node_id, "number", value=value)


def wire(b, node_id, kind, *sources, **settings):
    """Add ``kind`` and wire ``sources`` (``"node.port"``, in port order) into its input ports."""
    b.add(node_id, kind, **settings)
    ports = {
        "multiply": ["factors"], "add": ["terms"], "min": ["values"], "max": ["values"],
        "and": ["inputs"], "or": ["inputs"], "subtract": ["a", "b"], "compare": ["a", "b"],
        "power": ["base", "exponent"], "if": ["condition", "then", "else"], "lookup": ["index"],
    }.get(kind, ["in"])  # fmt: skip
    for i, src in enumerate(sources):
        b.link(src, f"{node_id}.{ports[min(i, len(ports) - 1)]}")
    return f"{node_id}.out" if kind not in ("compare", "and", "or", "not") else f"{node_id}.result"


def runs_clean(b):
    assert errors(check(b.graph)) == []
    assert [p.message for p in dryrun.problems(b.graph)] == []


def score(b, run):
    return evaluate(b.graph, run, strict=True).score


# Line: tiles by try -------------------------------------------------------------------------------

FIELDS_STRETCH = [
    {"key": "reached", "label": "Reached", "kind": "tick"},
    {"key": "tiles", "label": "Tiles", "kind": "number"},
    {"key": "lop", "label": "Lack of progress", "kind": "number"},
]


def line_tiles_graph():
    b = GraphBuilder("line", "Line tiles")
    b.add("stretch", "list", "Stretches", fields=FIELDS_STRETCH)
    b.add("last", "list", "Last stretch", fields=FIELDS_STRETCH[1:])
    b.add("per_try", "lookup", "Points per tile", values=[5, 3, 1, 0])
    b.add("per_try_last", "lookup", "Points per tile (last)", values=[5, 3, 1, 0])
    b.link("stretch.lop", "per_try.index")
    b.link("last.lop", "per_try_last.index")
    b.add("tile_points", "multiply")
    b.many(["per_try.out", "stretch.tiles"], "tile_points.factors")
    b.add("zero", "number", value="0")
    b.add("scored", "if")
    b.link("stretch.reached", "scored.condition")
    b.link("tile_points.out", "scored.then")
    b.link("zero.value", "scored.else")
    b.add("sum_stretches", "sum")
    b.link("scored.out", "sum_stretches.in")
    b.add("last_points", "multiply")
    b.many(["per_try_last.out", "last.tiles"], "last_points.factors")
    b.add("sum_last", "sum")
    b.link("last_points.out", "sum_last.in")
    b.add("total", "add")
    b.many(["sum_stretches.out", "sum_last.out"], "total.terms")
    b.link("total.out", "final.score")
    return b


def test_line_tile_points_by_try_count_only_reached_stretches_and_the_last_stretch_always():
    b = line_tiles_graph()
    runs_clean(b)
    run = {
        "stretch": [
            {"reached": True, "tiles": 4, "lop": 0},  # 4 x 5 = 20
            {"reached": True, "tiles": 3, "lop": 1},  # 3 x 3 = 9
            {"reached": False, "tiles": 5, "lop": 0},  # not reached
            {"reached": True, "tiles": 2, "lop": 7},  # beyond the table: last value, 0
        ],
        "last": [{"tiles": 6, "lop": 2}],  # 6 x 1 = 6
    }
    assert score(b, run) == 35
    assert score(b, {}) == 0


# Line: the rescue-order multiplier ------------------------------------------------------------


def rescue_multiplier():
    b = GraphBuilder("line", "Rescue order")
    live_dead = [{"key": "live", "label": "Live"}, {"key": "dead", "label": "Dead"}]
    zones = [{"key": "green", "label": "Green"}, {"key": "red", "label": "Red"}]
    b.add(
        "in_order", "list", "Rescue order",
        fields=[
            {"key": "kind", "label": "Kind", "kind": "choice", "options": live_dead},
            {"key": "zone", "label": "Zone", "kind": "choice", "options": zones},
        ],
    )  # fmt: skip
    b.add("points", "count", "Points so far")
    b.add("evac", "count", "Evacuation lack of progress")
    b.add("live_victims", "count", "Live victims on the map")
    for node_id, value in (("start", "1.4"), ("step", "0.05"), ("floor", "1.25")):
        num(b, node_id, value)
    live_right = wire(b, "live_right", "and", "in_order.kind.live", "in_order.zone.green")
    before = wire(b, "before", "running_count", live_right)
    enough = wire(b, "enough", "compare", before, "live_victims.count", op="gte")
    dead_right = wire(b, "dead_right", "and", "in_order.kind.dead", "in_order.zone.red", enough)
    counts = wire(b, "counts", "or", live_right, dead_right)
    counted = wire(b, "counted", "count_yes", counts)
    less = wire(b, "less", "multiply", "step.value", "evac.count")
    raw_factor = wire(b, "raw_factor", "subtract", "start.value", less)
    factor = wire(b, "factor", "max", raw_factor, "floor.value")
    multiplier = wire(b, "multiplier", "power", factor, counted)
    scaled = wire(b, "scaled", "multiply", "points.count", multiplier)
    rounded = wire(b, "rounded", "round", scaled)
    b.link(rounded, "final.score")
    return b


def victims(*rows):
    return [{"kind": k, "zone": z} for k, z in rows]


@pytest.mark.parametrize(
    ("evac", "expected"),
    [
        (0, 274),  # 1.4 ** 3 = 2.744
        (1, 246),  # 1.35 ** 3 = 2.460375
        (2, 220),  # 1.30 ** 3 = 2.197
        (3, 195),  # 1.25 ** 3 = 1.953125
        (4, 195),  # 1.4 - 0.2 = 1.2 would be 1.728; the floor keeps 1.25
        (9, 195),
    ],
)
def test_the_multiplier_drops_with_evacuation_lack_of_progress_down_to_the_floor(evac, expected):
    b = rescue_multiplier()
    runs_clean(b)
    run = {
        "in_order": victims(("live", "green"), ("live", "green"), ("dead", "red")),
        "points": 100,
        "evac": evac,
        "live_victims": 2,
    }
    assert score(b, run) == expected


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([("live", "red")], 100),  # a live victim in the wrong zone gives x1
        (
            [("live", "red"), ("live", "green"), ("dead", "red")],
            135,
        ),  # one live counted, one dead too early
        (
            [("dead", "red"), ("live", "green"), ("live", "green")],
            182,
        ),  # 1.35 ** 2 = 1.8225: dead came first
        (
            [("live", "green"), ("dead", "red"), ("live", "green")],
            182,
        ),  # dead before the last live: not counted
        (
            [("live", "green"), ("live", "green"), ("dead", "red")],
            246,
        ),  # dead after all live: counted
        (
            [("live", "green"), ("live", "green"), ("dead", "green")],
            182,
        ),  # a dead one in the wrong zone
        ([], 100),
    ],
)
def test_dead_victims_count_only_after_all_live_ones_are_counted(rows, expected):
    run = {"in_order": victims(*rows), "points": 100, "evac": 1, "live_victims": 2}
    assert score(rescue_multiplier(), run) == expected


# Maze: kits by quantity ---------------------------------------------------------------------------


def maze_kits():
    b = GraphBuilder("maze", "Kits")
    b.add(
        "victims", "list", "Victims",
        fields=[
            {"key": "scored", "label": "Scored", "kind": "tick"},
            {"key": "kits", "label": "Kits", "kind": "count"},
            {"key": "allowed", "label": "Allowed", "kind": "count"},
        ],
    )  # fmt: skip
    num(b, "zero", "0")
    num(b, "eight", "8")
    capped = wire(b, "capped", "min", "victims.kits", "victims.allowed")
    q = wire(b, "q", "if", "victims.scored", capped, "zero.value")
    earlier = wire(b, "earlier", "running_sum", q)
    with_this = wire(b, "with_this", "add", earlier, q)
    total_now = wire(b, "total_now", "min", with_this, "eight.value")
    total_before = wire(b, "total_before", "min", earlier, "eight.value")
    given = wire(b, "given", "subtract", total_now, total_before)
    points = wire(b, "points", "lookup", given, values=["0", "10", "30"])
    total = wire(b, "total", "sum", points)
    b.link(total, "final.score")
    return b


def kit_rows(*rows):
    return {"victims": [{"scored": s, "kits": k, "allowed": a} for s, k, a in rows]}


def test_kits_are_paid_by_quantity_and_capped_by_the_allowed_number():
    b = maze_kits()
    runs_clean(b)
    # q = 2, min(3, 1) = 1, unscored 0, 2: given 2, 1, 0, 2 -> 30 + 10 + 0 + 30
    rows = kit_rows((True, 2, 2), (True, 3, 1), (False, 2, 2), (True, 2, 2))
    assert score(b, rows) == 70
    assert score(b, kit_rows((True, 5, 2))) == 30  # five kits but two allowed
    assert score(b, kit_rows((True, 1, 3))) == 10
    assert score(b, kit_rows((True, 0, 3))) == 0


def test_only_the_first_eight_kits_in_row_order_are_paid():
    b = maze_kits()
    # q = 2 each: earlier 0, 2, 4, 6, 8 -> given 2, 2, 2, 2, 0
    assert score(b, kit_rows(*[(True, 2, 2)] * 5)) == 120
    # 7 kits then a row of 3: only 1 of the 3 still counts -> 30 + 10
    assert score(b, kit_rows((True, 4, 4), (True, 3, 3), (True, 3, 3))) == 30 + 30 + 10


# Maze: victim by category -------------------------------------------------------------------------


def maze_victims():
    b = GraphBuilder("maze", "Victims")
    b.add(
        "v", "list", "Victims",
        fields=[
            {"key": "scored", "label": "Scored", "kind": "tick"},
            {"key": "type", "label": "Type", "kind": "choice",
             "options": [{"key": "victim", "label": "Victim"}, {"key": "other", "label": "Other"}]},
            {"key": "tile", "label": "Tile", "kind": "choice",
             "options": [{"key": "normal", "label": "Normal"}, {"key": "floating", "label": "Floating"}]},
        ],
    )  # fmt: skip
    for node_id, value in (("zero", "0"), ("one", "1"), ("two", "2")):
        num(b, node_id, value)
    other = wire(b, "other", "if", "v.type.other", "two.value", "zero.value")
    floating = wire(b, "floating", "if", "v.tile.floating", "one.value", "zero.value")
    index = wire(b, "index", "add", other, floating)
    pts = wire(b, "pts", "lookup", index, values=[5, 15, 10, 30])
    gated = wire(b, "gated", "if", "v.scored", pts, "zero.value")
    total = wire(b, "total", "sum", gated)
    b.link(total, "final.score")
    return b


def test_a_victim_scores_by_its_type_and_tile_through_a_lookup():
    b = maze_victims()
    runs_clean(b)
    rows = [
        {"scored": True, "type": "victim", "tile": "normal"},  # 5
        {"scored": True, "type": "victim", "tile": "floating"},  # 15
        {"scored": True, "type": "other", "tile": "normal"},  # 10
        {"scored": True, "type": "other", "tile": "floating"},  # 30
        {"scored": False, "type": "other", "tile": "floating"},  # not scored
    ]
    assert score(b, {"v": rows}) == 60
    assert score(b, {"v": rows[:1]}) == 5


# Maze: blue tile by visit -------------------------------------------------------------------------


def blue_tile(*, first_visits=False):
    b = GraphBuilder("maze", "Blue")
    b.add(
        "blue",
        "list",
        "Blue tiles",
        fields=[{"key": "visits", "label": "Visits", "kind": "number"}],
    )
    num(b, "one", "1")
    if first_visits:
        first = wire(b, "first", "compare", "blue.visits", "one.value", op="eq")
        b.link(wire(b, "count", "count_yes", first), "final.score")
        return b
    num(b, "zero", "0")
    visited = wire(b, "visited", "compare", "blue.visits", "zero.value", op="gt")
    which = wire(b, "which", "subtract", "blue.visits", "one.value")
    pts = wire(b, "pts", "lookup", which, values=[30, 20, 10, 0])
    chosen = wire(b, "chosen", "if", visited, pts, "zero.value")
    b.link(wire(b, "total", "sum", chosen), "final.score")
    return b


def test_a_blue_tile_pays_by_which_visit_it_was():
    b = blue_tile()
    runs_clean(b)
    # visits 1, 2, 0, 3, 9 -> 30, 20, none, 10, 0
    assert score(b, {"blue": [{"visits": v} for v in (1, 2, 0, 3, 9)]}) == 60


def test_the_first_visits_are_counted_with_count_yes():
    b = blue_tile(first_visits=True)
    runs_clean(b)
    assert score(b, {"blue": [{"visits": v} for v in (1, 2, 1, 0, 1)]}) == 3


# Floor and ceiling --------------------------------------------------------------------------------


@pytest.mark.parametrize(("points", "expected"), [(-30, 0), (50, 50), (500, 100)])
def test_floor_and_ceiling_are_highest_and_lowest(points, expected):
    b = GraphBuilder("line", "t")
    b.add("p", "count", min=-1000, max=1000)
    num(b, "zero", "0")
    num(b, "hundred", "100")
    floored = wire(b, "floored", "max", "p.count", "zero.value")
    capped = wire(b, "capped", "min", floored, "hundred.value")
    b.link(capped, "final.score")
    runs_clean(b)
    assert score(b, {"p": points}) == expected
