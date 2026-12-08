"""Stored version 1 and 2 rule graphs are read as the same rule in version 3 (generic math nodes)."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rescue.models import RescueRun
from rescue.rules import library
from rescue.rules.graph import dryrun, model
from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.check import check, errors
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.models import content_hash
from rescue.rules.service import rule_set_for, score_run
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.test_rules_graph_parity import ADAPTERS, score_with_graph
from rescue.tests.test_rules_service import PAYLOAD, _map_with_two_checkpoints
from rescue.tests.views_helpers import _run_stage

FIXTURES = Path(__file__).parent / "fixtures"
V2 = json.loads((FIXTURES / "rule_graphs_v2.json").read_text(encoding="utf-8"))["graphs"]
PARITY = json.loads((FIXTURES / "rule_parity.json").read_text(encoding="utf-8"))["sets"]
TECHNICAL = [name for name in V2 if "Technical" in name]
OLD_TYPES = {
    "fixed", "pointsPer", "deduction", "bonus", "floor", "ceiling", "rounding", "condition",
    "table", "rowCount", "factorConst", "factorCount", "factorList",
}  # fmt: skip


def bundled(name):
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    return next(e["definition"] for e in entries if e["name"] == name)


# The nine and one bundled graphs of version 2 ----------------------------------------------------


@pytest.mark.parametrize("name", V2)
def test_a_version_2_bundled_graph_is_read_as_a_clean_version_3_graph(name):
    old = V2[name]
    graph = model.read(old)
    assert old["version"] == 2, "reading must not change the stored graph"
    assert graph["version"] == 3
    assert {n["type"] for n in graph["nodes"]} <= set(NODE_TYPES) - OLD_TYPES
    problems = check(graph)
    assert errors(problems) == []
    assert {p.code for p in problems} <= ({"no-binds"} if name in TECHNICAL else set())
    assert [p.message for p in dryrun.problems(graph)] == []
    # The input nodes, their ids and binds are kept as they were.
    inputs = [n for n in old["nodes"] if NODE_TYPES.get(n["type"]) and n["type"] != "final"]
    kept = {n["id"]: n for n in graph["nodes"]}
    for n in inputs:
        if n["type"] in ("tick", "ticks", "count", "capped", "list", "time"):
            assert kept[n["id"]]["binds"] == n["binds"]
            assert kept[n["id"]]["settings"] == n["settings"]


@pytest.mark.parametrize("name", V2)
def test_the_bundled_library_is_the_converted_version_2_graph(name):
    assert model.canonical(bundled(name)) == model.canonical(V2[name])


@pytest.mark.parametrize("name", list(PARITY))
def test_the_converted_graph_scores_the_fixture_runs(name):
    graph = model.read(V2[name])
    entry = PARITY[name]
    adapter = next(a for word, a in ADAPTERS.items() if word in name.lower())
    sample = entry["runs"][::3]
    assert len(sample) >= 100
    for run in sample:
        run_map = None
        if entry["maps"]:
            run_map = SimpleNamespace(definition=entry["maps"][run["map"]])
        got = score_with_graph(adapter, run_map, run["payload"], graph)
        want = run["expected"]
        if want == "refused":
            assert got is InvalidJudgeLog
        else:
            assert got == (want["score"], want["raw"], want["time"])


def as_version_1(graph: dict) -> dict:
    """The version 1 form of a version 2 graph: what rule sets stored before map items went away."""
    old = copy.deepcopy(graph)
    old["version"] = 1
    for n in old["nodes"]:
        if n["type"] == "ticks":
            n["type"] = "tickMap"
            n["settings"]["mapItem"] = n["binds"].rsplit(".", 1)[1]
        elif n["type"] == "list":
            n["settings"]["rows"] = {"from": "judge", "what": "rows"}
            for f in n["settings"]["fields"]:
                f["by"] = "judge"
    return old


@pytest.mark.parametrize("name", ["Rescue Line 2026", "Rescue Maze 2026"])
def test_the_content_hash_is_of_the_converted_form_and_the_same_for_versions_1_and_2(name):
    v2, v1 = V2[name], as_version_1(V2[name])
    assert v1["version"] == 1 and v1["nodes"] != v2["nodes"]
    assert model.read(v1) == model.read(v2)
    assert content_hash(v1) == content_hash(v2) == content_hash(model.read(v2))
    assert content_hash(model.read(v2)) == content_hash(copy.deepcopy(model.read(v2)))
    moved = model.read(v2)
    moved["nodes"][0]["pos"] = {"x": 1, "y": 2}
    assert content_hash(moved) == content_hash(v2)


def _keys_in_database_order(value):
    """The key order PostgreSQL's jsonb hands back (shorter keys first, then by name)."""
    if isinstance(value, dict):
        ordered = sorted(value.items(), key=lambda kv: (len(kv[0]), kv[0]))
        return {k: _keys_in_database_order(v) for k, v in ordered}
    if isinstance(value, list):
        return [_keys_in_database_order(v) for v in value]
    return value


@pytest.mark.parametrize("name", list(V2))
def test_the_converted_graph_and_its_hash_do_not_depend_on_key_order(name):
    reordered = json.loads(json.dumps(_keys_in_database_order(V2[name])))
    assert model.read(reordered) == model.read(V2[name])
    assert content_hash(reordered) == content_hash(V2[name])


def test_unknown_keys_survive_and_a_newer_version_is_refused():
    old = as_version_1(V2["Rescue Line 2026"])
    old["future"] = 1
    old["nodes"][1]["future"] = "node"
    old["nodes"][1]["settings"]["future"] = {"a": 1}
    new = model.read(old)
    assert new["future"] == 1
    kept = next(n for n in new["nodes"] if n["id"] == old["nodes"][1]["id"])
    assert kept["future"] == "node" and kept["settings"]["future"] == {"a": 1}
    with pytest.raises(model.GraphFormatError, match="version 4"):
        model.read({**new, "version": 4})
    assert model.read(new) is new  # version 3 is read as it is


# Each old node type, converted ---------------------------------------------------------------------


class Old:
    """A version 2 graph with the old node types, scored through the converter."""

    def __init__(self, league="line"):
        self.graph = {
            "format": model.FORMAT, "version": 2, "name": "t", "league": league,
            "nodes": [{"id": "final", "type": "final", "label": "Final", "settings": {}}],
            "links": [],
        }  # fmt: skip

    def add(self, node_id, type, **settings):
        node = {"id": node_id, "type": type, "label": node_id, "settings": settings}
        if type in ("tick", "ticks", "count", "capped", "list", "time"):
            node["binds"] = ""
        self.graph["nodes"].append(node)
        return node_id

    def wire(self, src, dst, **settings):
        a, b = src.split(".", 1), dst.split(".", 1)
        link = {
            "id": f"l{len(self.graph['links']) + 1}", "type": "points",
            "from": {"node": a[0], "port": a[1]}, "to": {"node": b[0], "port": b[1]},
        }  # fmt: skip
        if settings:
            link["settings"] = settings
        self.graph["links"].append(link)

    def score(self, run=None, **kwargs):
        converted = model.read(self.graph)
        assert errors(check(converted)) == [], [p.message for p in check(converted)]
        return evaluate(converted, run or {}, strict=True).score


def test_points_per_deduction_and_fixed():
    g = Old()
    g.add("c", "count")
    g.add("each", "pointsPer", points=10)
    g.add("cut", "deduction", pointsOff=5)
    g.add("start", "fixed", points=20)
    g.add("total", "sum", carries="points")
    g.wire("c.count", "each.count")
    g.wire("c.count", "cut.count")
    g.wire("each.points", "total.terms")
    g.wire("cut.points", "total.terms")
    g.wire("start.points", "total.terms")
    g.wire("total.out", "final.score")
    assert g.score({"c": 4}) == 40 - 20 + 20
    assert g.score({"c": 0}) == 20
    assert g.score({}) == 20


@pytest.mark.parametrize(("count", "expected"), [(0, 60), (4, 40), (20, -40)])
def test_bonus_adds_what_is_wired_to_its_constant(count, expected):
    g = Old()
    g.add("c", "count")
    g.add("lop", "pointsPer", points=-5)
    g.add("bonus", "bonus", constant=60)
    g.wire("c.count", "lop.count")
    g.wire("lop.points", "bonus.terms")
    g.wire("bonus.points", "final.score")
    assert g.score({"c": count}) == expected


def test_a_bonus_with_nothing_wired_in_is_its_constant():
    g = Old()
    g.add("bonus", "bonus", constant=60)
    g.wire("bonus.points", "final.score")
    assert g.score() == 60


@pytest.mark.parametrize(
    ("points", "floor", "ceiling"), [(-30, 0, -30), (50, 50, 50), (500, 500, 100)]
)
def test_floor_never_lower_and_ceiling_never_higher(points, floor, ceiling):
    for kind, value, expected in (("floor", 0, floor), ("ceiling", 100, ceiling)):
        g = Old()
        g.add("p", "count", min=-1000, max=1000)
        g.add("pp", "pointsPer", points=1)
        g.add("limit", kind, value=value)
        g.wire("p.count", "pp.count")
        g.wire("pp.points", "limit.in")
        g.wire("limit.out", "final.score")
        assert g.score({"p": points}) == expected


@pytest.mark.parametrize(
    ("factor", "expected"), [(1350, 142), (1300, 137), (1100, 116), (1250, 131)]
)
def test_rounding_goes_half_up_after_a_factor(factor, expected):
    # 105 x 1.35 = 141.75, x 1.3 = 136.5 (half up), x 1.1 = 115.5 (half up), x 1.25 = 131.25.
    g = Old()
    g.add("p", "fixed", points=105)
    g.add("f", "factorConst", factorMilli=factor)
    g.add("m", "multiply")
    g.add("r", "rounding")
    g.wire("p.points", "m.points")
    g.wire("f.factor", "m.factors")
    g.wire("m.out", "r.in")
    g.wire("r.out", "final.score")
    assert g.score() == expected


def test_a_score_without_a_rounding_node_is_still_rounded_at_final():
    g = Old()
    g.add("p", "fixed", points=105)
    g.add("f", "factorConst", factorMilli=1350)
    g.add("m", "multiply")
    g.wire("p.points", "m.points")
    g.wire("f.factor", "m.factors")
    g.wire("m.out", "final.score")
    assert g.score() == 142


@pytest.mark.parametrize(
    ("mode", "ticks", "expected"),
    [
        ("all", (True, True), 7),
        ("all", (True, False), 3),
        ("all", (False, False), 3),
        ("any", (True, False), 7),
        ("any", (False, True), 7),
        ("any", (False, False), 3),
    ],
)
def test_condition_all_or_any_with_otherwise(mode, ticks, expected):
    g = Old()
    g.add("a", "tick")
    g.add("b", "tick")
    g.add("v", "fixed", points=7)
    g.add("c", "condition", carries="points", mode=mode, otherwise=3)
    g.wire("v.points", "c.value")
    g.wire("a.value", "c.if")
    g.wire("b.value", "c.if")
    g.wire("c.out", "final.score")
    assert g.score({"a": ticks[0], "b": ticks[1]}) == expected


def test_condition_on_one_tick_and_a_factor_otherwise_is_neutral():
    g = Old()
    g.add("a", "tick")
    g.add("p", "fixed", points=100)
    g.add("f", "factorConst", factorMilli=1500)
    g.add("c", "condition", carries="factor", mode="all", otherwise=None)
    g.add("m", "multiply")
    g.wire("f.factor", "c.value")
    g.wire("a.value", "c.if")
    g.wire("p.points", "m.points")
    g.wire("c.out", "m.factors")
    g.wire("m.out", "final.score")
    assert g.score({"a": True}) == 150
    assert g.score({"a": False}) == 100


@pytest.mark.parametrize(
    ("op", "count", "expected"),
    [
        ("gt", 5, 0), ("gt", 6, 1), ("gte", 5, 1), ("gte", 4, 0), ("lt", 4, 1), ("lt", 5, 0),
    ],
)  # fmt: skip
def test_compare_gt_gte_lt_against_its_limit(op, count, expected):
    g = Old()
    g.add("c", "count")
    g.add("cmp", "compare", carries="count", op=op, limit=5)
    g.add("one", "fixed", points=1)
    g.add("gate", "condition", carries="points", mode="all", otherwise=0)
    g.wire("c.count", "cmp.value")
    g.wire("one.points", "gate.value")
    g.wire("cmp.result", "gate.if")
    g.wire("gate.out", "final.score")
    assert g.score({"c": count}) == expected


def units(g, run, table="t"):
    """The score when ``table``'s rows-counted output is paid at 1 point each."""
    other = copy.deepcopy(g)
    other.graph["links"] = [x for x in other.graph["links"] if x["to"]["node"] != "final"]
    other.add("per", "pointsPer", points=1)
    other.wire(f"{table}.units", "per.count")
    other.wire("per.points", "final.score")
    return other.score(run)


def _rows(g, fields, table_id="t", **settings):
    g.add("rows", "list", fields=fields)
    g.add(table_id, "table", **settings)
    g.wire("rows.rows", f"{table_id}.rows")


def _kind(key, *options):
    return {
        "key": key,
        "label": key,
        "kind": "choice",
        "options": [{"key": o, "label": o} for o in options],
    }


def test_table_by_category_counts_only_the_ticked_rows():
    g = Old()
    _rows(
        g, [_kind("kind", "a", "b", "c"), {"key": "ok", "kind": "tick", "label": "ok"}],
        lookup="category", by=["kind"], rowsWhere="ok", table={"a": 5, "b": 9, "c": 2},
    )  # fmt: skip
    g.wire("t.points", "final.score")
    rows = [
        {"kind": "a", "ok": True}, {"kind": "b", "ok": True}, {"kind": "b", "ok": False},
        {"kind": "c", "ok": True},
    ]  # fmt: skip
    assert g.score({"rows": rows}) == 16
    assert units(g, {"rows": rows}) == 3


def test_table_by_two_category_fields_and_a_missing_combination_gives_0():
    g = Old()
    _rows(
        g, [_kind("type", "x", "y"), _kind("tile", "lin", "float")],
        lookup="category", by=["type", "tile"], rowsWhere="", table={"x|lin": 5, "x|float": 15, "y|float": 30},
    )  # fmt: skip
    g.wire("t.points", "final.score")
    rows = [
        {"type": t, "tile": f}
        for t, f in (("x", "lin"), ("x", "float"), ("y", "lin"), ("y", "float"))
    ]
    assert g.score({"rows": rows}) == 5 + 15 + 0 + 30


def test_table_by_attempt_counts_the_rows_with_a_try():
    g = Old()
    _rows(g, [{"key": "tries", "label": "tries", "kind": "count"}], lookup="attempt", field="tries", rowsWhere="", table=[30, 20, 10])  # fmt: skip
    g.wire("t.points", "final.score")
    run = {
        "rows": [{"tries": n} for n in (1, 2, 0, 5)]
    }  # 30, 20, nothing, 10 (past the table: the last)
    assert g.score(run) == 60
    assert units(g, run) == 3


def test_table_by_quantity_caps_each_row_and_all_rows_together():
    g = Old()
    fields = [
        {"key": "ok", "label": "ok", "kind": "tick"},
        {"key": "kits", "label": "kits", "kind": "count"},
        {"key": "allowed", "label": "allowed", "kind": "count"},
    ]
    _rows(g, fields, lookup="quantity", field="kits", capField="allowed", rowsWhere="ok", totalCap=4, table={"1": 10, "2": 30})  # fmt: skip
    g.wire("t.points", "final.score")
    rows = [
        {"ok": True, "kits": 3, "allowed": 2},  # 2 kits: 30
        {"ok": False, "kits": 2, "allowed": 2},  # not counted, uses none of the 4
        {"ok": True, "kits": 3, "allowed": 3},  # 2 of the 4 left: 30
        {"ok": True, "kits": 2, "allowed": 2},  # none left: 0
    ]
    assert g.score({"rows": rows}) == 60
    assert units(g, {"rows": rows}) == 4
    assert units(g, {"rows": [{"ok": True, "kits": 1, "allowed": 3}]}) == 1


def test_table_by_quantity_past_its_last_key_pays_the_last_key():
    g = Old()
    _rows(g, [{"key": "n", "label": "n", "kind": "count"}], lookup="quantity", field="n", table={"1": 10, "3": 50})  # fmt: skip
    g.wire("t.points", "final.score")
    assert [g.score({"rows": [{"n": n}]}) for n in (0, 1, 2, 3, 9)] == [0, 10, 10, 50, 50]


def test_table_per_tile_by_attempt():
    g = Old()
    fields = [
        {"key": "reached", "label": "reached", "kind": "tick"},
        {"key": "tiles", "label": "tiles", "kind": "number"},
        {"key": "lop", "label": "lop", "kind": "count"},
    ]
    _rows(g, fields, lookup="perTile", rowsWhere="reached", tilesField="tiles", attemptsField="lop", table=[5, 3, 1, 0])  # fmt: skip
    g.wire("t.points", "final.score")
    rows = [
        {"reached": True, "tiles": 4, "lop": 0},  # 20
        {"reached": True, "tiles": 3, "lop": 1},  # 9
        {"reached": False, "tiles": 5, "lop": 0},  # not reached
        {"reached": True, "tiles": 2, "lop": 7},  # past the table: 0
        {"reached": True, "tiles": -1, "lop": 0},  # a map without a path: never below 0 tiles
    ]
    assert g.score({"rows": rows}) == 29
    assert units(g, {"rows": rows}) == 4  # the rows reached


@pytest.mark.parametrize(("mode", "expected"), [("ticked", 2), ("first", 3), ("sum", 8)])
def test_row_count_ticked_first_and_sum(mode, expected):
    g = Old()
    fields = [
        {"key": "ok", "label": "ok", "kind": "tick"},
        {"key": "visits", "label": "visits", "kind": "count"},
    ]
    g.add("rows", "list", fields=fields)
    g.add("n", "rowCount", mode=mode, field="ok" if mode == "ticked" else "visits")
    g.add("per", "pointsPer", points=1)
    g.wire("rows.rows", "n.rows")
    g.wire("n.count", "per.count")
    g.wire("per.points", "final.score")
    rows = [
        {"ok": True, "visits": 1}, {"ok": False, "visits": 1}, {"ok": True, "visits": 2},
        {"ok": False, "visits": 1}, {"ok": False, "visits": 3},
    ]  # fmt: skip
    assert g.score({"rows": rows}) == expected


def test_factor_const_count_and_multiply_in_link_order():
    g = Old()
    g.add("c", "count")
    g.add("p", "fixed", points=100)
    g.add("f", "factorConst", factorMilli=1100)
    g.add("fc", "factorCount", factorMilli=1100)
    g.add("m", "multiply")
    g.add("r", "rounding")
    g.wire("p.points", "m.points")
    g.wire("f.factor", "m.factors")
    g.wire("c.count", "fc.count")
    g.wire("fc.factor", "m.factors")
    g.wire("m.out", "r.in")
    g.wire("r.out", "final.score")
    assert g.score({"c": 0}) == 110  # 100 x 1.1
    assert g.score({"c": 2}) == 133  # 100 x 1.1 x 1.21 = 133.1


def list_factor(**settings):
    g = Old()
    fields = [_kind("kind", "live", "dead"), _kind("zone", "green", "red")]
    g.add("rows", "list", fields=fields)
    g.add("live", "count")
    g.add("less", "count")
    g.add("p", "fixed", points=100)
    g.add(
        "f", "factorList",
        **{
            "factorMilli": 1400, "lessMilli": 0, "floorMilli": 0, "kindField": "kind",
            "zoneField": "zone", "rightZone": {"live": "green", "dead": "red"},
            "liveKind": "live", "deadKind": "dead", "deadAfterLive": False, **settings,
        },
    )  # fmt: skip
    g.add("m", "multiply")
    g.add("r", "rounding")
    g.wire("rows.rows", "f.entries")
    g.wire("p.points", "m.points")
    g.wire("f.factor", "m.factors")
    g.wire("m.out", "r.in")
    g.wire("r.out", "final.score")
    return g


def victims(*rows):
    return [{"kind": k, "zone": z} for k, z in rows]


def test_factor_list_counts_the_entries_in_their_right_zone():
    g = list_factor()
    rows = victims(("live", "green"), ("dead", "red"), ("live", "red"), ("dead", "green"))
    assert g.score({"rows": rows}) == 196  # two count: 1.4 ** 2 = 1.96
    assert g.score({"rows": []}) == 100


def test_factor_list_less_per_count_never_below_the_floor():
    g = list_factor(lessMilli=50, floorMilli=1250)
    g.wire("less.count", "f.less")
    rows = victims(("live", "green"), ("live", "green"))
    assert [g.score({"rows": rows, "less": n}) for n in (0, 1, 2, 3, 9)] == [
        196,
        182,
        169,
        156,
        156,
    ]


@pytest.mark.parametrize(
    ("rows", "needed", "expected"),
    [
        ((("live", "green"), ("dead", "red")), 2, 140),  # the dead one is too early
        ((("live", "green"), ("live", "green"), ("dead", "red")), 2, 274),
        ((("dead", "red"), ("live", "green"), ("live", "green")), 2, 196),
        ((("live", "green"), ("dead", "red"), ("live", "green")), 2, 196),
        ((("live", "green"), ("dead", "green")), 1, 140),  # a dead one in the wrong zone
        ((("dead", "red"),), 0, 140),  # nothing needed first
    ],
)
def test_factor_list_dead_victims_count_only_after_the_live_ones_are_counted(
    rows, needed, expected
):
    g = list_factor(deadAfterLive=True)
    g.wire("live.count", "f.needed")
    assert g.score({"rows": victims(*rows), "live": needed}) == expected


@pytest.mark.parametrize(("count", "expected"), [(5, 50), (12, 80), (8, 80)])
def test_a_link_cap_on_a_count_is_a_lowest_node_on_the_wire(count, expected):
    g = Old()
    g.add("c", "count")
    g.add("each", "pointsPer", points=10)
    g.wire("c.count", "each.count", cap=8)
    g.wire("each.points", "final.score")
    assert g.score({"c": count}) == expected
    assert all("cap" not in (link.get("settings") or {}) for link in model.read(g.graph)["links"])


@pytest.mark.parametrize(("count", "expected"), [(5, 50), (12, 100), (10, 100)])
def test_a_link_cap_on_points(count, expected):
    g = Old()
    g.add("c", "count")
    g.add("each", "pointsPer", points=10)
    g.add("total", "sum", carries="points")
    g.wire("c.count", "each.count")
    g.wire("each.points", "total.terms", cap=100)
    g.wire("total.out", "final.score")
    assert g.score({"c": count}) == expected


def test_a_time_wired_to_final_is_kept():
    g = Old("simulation")
    g.add("t", "time", limit=600)
    g.add("s", "count", min=0)
    g.add("pp", "pointsPer", points=1)
    g.wire("s.count", "pp.count")
    g.wire("pp.points", "final.score")
    g.wire("t.time", "final.time")
    result = evaluate(model.read(g.graph), {"s": 3, "t": 700})
    assert (result.score, result.time_seconds) == (3, 600)
    assert evaluate(model.read(g.graph), {"s": 3}).time_seconds is None


def test_ids_are_old_id_dot_part_and_the_old_node_keeps_its_place():
    g = Old()
    g.add("c", "count")
    g.add("each", "pointsPer", points=10)
    g.graph["nodes"][-1]["pos"] = {"x": 500, "y": 300}
    g.wire("c.count", "each.count")
    g.wire("each.points", "final.score")
    nodes = {n["id"]: n for n in model.read(g.graph)["nodes"]}
    assert set(nodes) == {"final", "c", "each.each", "each.out"}
    assert nodes["each.out"]["pos"] == {"x": 500, "y": 300}
    assert nodes["each.each"]["pos"]["x"] < 500


# A stage with stored version 2 rules --------------------------------------------------------------


@pytest.mark.django_db
def test_a_stage_with_version_2_rules_scores_like_one_with_the_bundled_ones():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    payload = {**PAYLOAD, "LoPs": [1, 0]}
    expected = score_run(run, payload)["score"]
    assert expected > 0
    rule_set.definition = copy.deepcopy(V2["Rescue Line 2026"])
    rule_set.save()
    assert rule_set_for(stage).definition["version"] == 2
    assert score_run(run, payload)["score"] == expected
    rule_set.definition = as_version_1(V2["Rescue Line 2026"])
    rule_set.save()
    assert score_run(run, payload)["score"] == expected
    assert RescueRun.objects.filter(pk=run.pk).exists()
