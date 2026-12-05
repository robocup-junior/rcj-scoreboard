import time
from fractions import Fraction

import pytest

from rescue.rules.graph.nodes import MAX_EXPONENT, NODE_FUNCS


def _run(type_name, settings, **ins):
    return NODE_FUNCS[type_name](settings, {k: [v] for k, v in ins.items()}, None)


@pytest.mark.parametrize(
    ("count", "milli", "expected"),
    [
        (0, 1100, Fraction(1)),
        (1, 1100, Fraction(11, 10)),
        (3, 1100, Fraction(1331, 1000)),
        (2, 1050, Fraction(441, 400)),
    ],
)
def test_factor_count_matches_hand_computed_values(count, milli, expected):
    out = _run("factorCount", {"factorMilli": milli}, count=count)["factor"]
    assert isinstance(out, Fraction)
    assert out == expected


def test_a_factor_from_a_huge_count_returns_at_once():
    start = time.perf_counter()
    huge = _run("factorCount", {"factorMilli": 1100}, count=10**18)["factor"]
    assert time.perf_counter() - start < 0.5
    assert huge == _run("factorCount", {"factorMilli": 1100}, count=MAX_EXPONENT)["factor"]
    assert huge == Fraction(11, 10) ** 1000


EVAC = {
    "factorMilli": 1400,
    "lessMilli": 50,
    "floorMilli": 1250,
    "kindField": "kind",
    "zoneField": "zone",
    "rightZone": {"live": "green", "dead": "red"},
    "liveKind": "live",
    "deadKind": "dead",
    "deadAfterLive": True,
}


def _evac(entries, less=0, needed=0):
    return _run("factorList", EVAC, entries=entries, less=less, needed=needed)["factor"]


def _live(zone="green"):
    return {"kind": "live", "zone": zone}


def _dead(zone="red"):
    return {"kind": "dead", "zone": zone}


def test_evacuation_multiplier_examples_from_the_2026_rules():
    assert _evac([_live()]) == Fraction(14, 10)
    assert _evac([_live(), _live()]) == Fraction(14, 10) ** 2
    assert _evac([_live()] * 3, less=2) == Fraction(13, 10) ** 3
    assert _evac([_live()] * 5, less=4) == Fraction(125, 100) ** 5  # floor
    assert _evac([_live("red")]) == 1
    assert _evac([_live(), _dead()], needed=1) == Fraction(14, 10) ** 2
    assert _evac([_dead(), _live()], needed=1) == Fraction(14, 10)  # dead first counts nothing
    assert _evac([_live(), _dead()], needed=2) == Fraction(14, 10)
    assert _evac([]) == 1


def test_a_list_row_missing_a_field_scores_with_zero_not_an_error():
    assert _evac([{"kind": "live"}, {}, {"zone": "green"}]) == 1
    cat = {"lookup": "category", "by": ["a", "b"], "table": {"x|y": 5}}
    assert _run("table", cat, rows=[{"a": "x"}])["points"] == 0
    assert _run("rowCount", {"mode": "sum", "field": "n"}, rows=[{}, {"n": "junk"}])["count"] == 0
    tile = {"lookup": "perTile", "tilesField": "t", "attemptsField": "a", "table": [10, 5]}
    assert _run("table", tile, rows=[{}])["points"] == 0


def test_table_by_category_missing_category_is_zero():
    s = {"lookup": "category", "by": ["kind", "zone"], "table": {"live|green": 25, "dead|red": 10}}
    rows = [_live(), _dead(), _live("red"), {"kind": "dead", "zone": "green"}]
    assert _run("table", s, rows=rows) == {"points": 35, "units": 4}
    ticked = {**s, "rowsWhere": "on"}
    assert _run("table", ticked, rows=[{**_live(), "on": True}, _dead()]) == {
        "points": 25,
        "units": 1,
    }


def test_table_attempt_skips_nonpositive_and_uses_last_row_for_later_attempts():
    s = {"lookup": "attempt", "field": "a", "table": [60, 40, 20]}
    rows = [{"a": 0}, {"a": -3}, {"a": 1}, {"a": 2}, {"a": 9}, {"a": "x"}, {"a": 10**18}]
    assert _run("table", s, rows=rows) == {"points": 60 + 40 + 20 + 20, "units": 4}


def test_table_per_tile_by_attempt():
    s = {"lookup": "perTile", "tilesField": "t", "attemptsField": "a", "table": [5, 3, 1]}
    rows = [
        {"t": 4, "a": 0},
        {"t": 2, "a": 1},
        {"t": 3, "a": 7},
        {"t": -2, "a": 0},
        {"t": 2, "a": -4},
    ]
    assert _run("table", s, rows=rows) == {"points": 20 + 6 + 3 + 0 + 10, "units": 5}


def test_table_quantity_caps_per_row_then_in_total():
    s = {
        "lookup": "quantity",
        "field": "q",
        "capField": "cap",
        "totalCap": 5,
        "table": {"1": 10, "2": 25, "4": 60},
    }
    rows = [{"q": 3, "cap": 2}, {"q": 9, "cap": 9}, {"q": 3, "cap": 9}, {"q": 0, "cap": 9}]
    # row 1: 2 -> 25; row 2: min(9, 5-2=3) -> key 2 -> 25; row 3: total used up
    assert _run("table", s, rows=rows) == {"points": 50, "units": 5}
    assert (
        _run("table", {**s, "capField": "", "totalCap": None}, rows=[{"q": 10**18}])["units"]
        == 10**18
    )


def test_row_count_modes():
    rows = [{"t": 1, "n": 2}, {"t": 0, "n": 3}, {"t": True, "n": -1}, {"n": 1}, "junk"]
    assert _run("rowCount", {"mode": "ticked", "field": "t"}, rows=rows)["count"] == 2
    assert _run("rowCount", {"mode": "first", "field": "n"}, rows=rows)["count"] == 1
    assert _run("rowCount", {"mode": "sum", "field": "n"}, rows=rows)["count"] == 6
