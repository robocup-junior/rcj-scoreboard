"""Review fixes of the rule graph editor: a stored 0, wrongly typed settings, the Connect to... list,
the lock, another editor's save and version 1 inputs on the Rules page."""

import copy
import json
import time
from fractions import Fraction
from unittest import mock

import pytest
from django.urls import reverse

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES, can_connect, new_node, ports_of
from rescue.rules.graph.check import check
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.graph.fields import current_values, read_settings
from rescue.rules.graph.nodes import NODE_FUNCS
from rescue.rules.graph.summary import summaries_json
from rescue.rules.models import content_hash
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_version1 import as_version_1

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("type_", ["factorConst", "factorCount"])
def test_a_stored_factor_of_zero_is_zero_and_a_missing_one_is_times_one(type_):
    run = lambda settings: NODE_FUNCS[type_](settings, {"count": [3]}, None)["factor"]  # noqa: E731
    assert run({"factorMilli": 0}) == Fraction(0)
    assert run({}) == Fraction(1) and run({"factorMilli": None}) == Fraction(1)


def test_a_factor_of_zero_makes_the_score_zero():
    b = GraphBuilder("line", "Zero")
    b.add("five", "fixed", points=5)
    b.add("zero", "factorConst", factorMilli=0)
    b.add("times", "multiply")
    b.add("round", "rounding")
    b.link("five.points", "times.points")
    b.link("zero.factor", "times.factors")
    b.link("times.out", "round.in")
    b.link("round.out", "final.score")
    assert check(b.graph) == [] and evaluate(b.graph, {}).score == 0


def test_a_time_limit_of_zero_is_a_limit():
    assert NODE_FUNCS["time"]({"limit": 0}, {}, 50)["time"] == 0
    assert NODE_FUNCS["time"]({"limit": None}, {}, 50)["time"] == 50


def _condition_score(carries, tick, **settings):
    """The final score of 100 points through a condition that carries points or a factor."""
    b = GraphBuilder("line", "Condition")
    b.add("tk", "tick", binds="line.exit")
    b.add("cond", "condition", carries=carries, **settings)
    b.link("tk.value", "cond.if")
    if carries == "factor":
        b.add("val", "factorConst", factorMilli=1500)
        b.add("hundred", "fixed", points=100)
        b.add("times", "multiply")
        b.add("round", "rounding")
        b.link("val.factor", "cond.value")
        b.link("hundred.points", "times.points")
        b.link("cond.out", "times.factors")
        b.link("times.out", "round.in")
        b.link("round.out", "final.score")
    else:
        b.add("hundred", "fixed", points=100)
        b.link("hundred.points", "cond.value")
        b.link("cond.out", "final.score")
    assert check(b.graph) == []
    return evaluate(b.graph, {"tk": tick}).score


def test_an_empty_otherwise_is_neutral_for_points_and_for_a_factor():
    assert NODE_TYPES["condition"].defaults["otherwise"] is None
    assert (_condition_score("points", False), _condition_score("points", True)) == (0, 100)
    assert (_condition_score("factor", False), _condition_score("factor", True)) == (100, 150)
    assert _condition_score("points", False, otherwise=3) == 3


def test_the_otherwise_field_may_be_left_empty():
    node = new_node("condition", "c")
    changed, found = read_settings(node, {"nodes": [node], "links": []}, {"otherwise": ""})
    assert found == {} and changed["settings"]["otherwise"] is None
    assert current_values(node, {"nodes": [node], "links": []})["otherwise"] is None


FORGED = [
    ("compare", {"op": []}),
    ("compare", {"op": "sideways"}),
    ("compare", {"limit": "5"}),
    ("table", {"by": "category"}),
    ("table", {"by": [1]}),
    ("table", {"lookup": {"a": 1}}),
    ("rowCount", {"mode": []}),
    ("rowCount", {"field": ["x"]}),
    ("condition", {"carries": "wat"}),
    ("condition", {"otherwise": "x"}),
    ("fixed", {"points": [1]}),
    ("factorConst", {"factorMilli": None}),
    ("factorList", {"rightZone": []}),
    ("list", {"fields": "nope"}),
    ("ticks", {"countAs": []}),
    ("floor", {"value": True}),
]


def _forged(type_, setting):
    b = GraphBuilder("line", "Forged")
    node = new_node(type_, "n")
    node["settings"].update(setting)
    b.graph["nodes"].append(node)
    return b.graph


@pytest.mark.parametrize(("type_", "setting"), FORGED)
def test_a_wrong_typed_setting_is_refused_by_the_check_and_never_raises(type_, setting):
    graph = _forged(type_, setting)
    key = next(iter(setting))
    found = [p for p in check(graph) if p.code == "setting-type"]
    assert found and found[0].nodes == ["n"] and found[0].field == key and key in found[0].message
    # Everything that reads a stored graph tolerates it.
    summaries_json(graph)
    node = graph["nodes"][-1]
    current_values(node, graph)
    read_settings(node, graph, {"label": "x"})


def test_the_bundled_rule_sets_have_no_setting_type_problem():
    from rescue.rules import library

    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    for entry in entries:
        assert not [p for p in check(entry["definition"]) if p.code == "setting-type"], entry[
            "name"
        ]


@pytest.mark.parametrize(("type_", "setting"), FORGED)
def test_a_forged_graph_is_refused_on_save_and_opens_in_the_pop_up(client, type_, setting):
    _stage, rule_set, url, graph = _editor(client)
    stored = copy.deepcopy(rule_set.definition)
    node = new_node(type_, "forged")
    node["settings"].update(setting)
    graph["nodes"].append(node)
    resp = _post(client, url, graph, "save")
    assert resp.status_code == 400 and "Not saved" in resp.content.decode()
    expected = 400 if "carries" in setting else 200  # the posted-shape check already refuses it
    assert _post(client, url, graph, "node_form", node="forged").status_code == expected
    assert _post(client, url, graph, "check").status_code == expected
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


def _big_graph(n):
    """A chain of ``n - 3`` nodes ending in the final, plus a loose input and a loose sum."""
    b = GraphBuilder("line", "Big")
    b.add("c0", "count", min=0)
    b.add("p1", "pointsPer", points=1)
    b.link("c0.count", "p1.count")
    previous = "p1.points"
    for i in range(2, n - 3):
        b.add(f"s{i}", "sum")
        b.link(previous, f"s{i}.terms")
        previous = f"s{i}.out"
    b.link(previous, "final.score")
    b.add("loose_in", "count", min=0)
    b.add("loose_out", "sum")
    return b.graph


def _offered(graph, node_id):
    from rescue.rules.editor_forms import _targets

    node = model.node(graph, node_id)
    return {
        (block["port"].id, value)
        for block in _targets(node, graph)
        for value, _label in block["choices"]
    }


def _by_can_connect(graph, node_id):
    node = model.node(graph, node_id)
    found = set()
    for port in ports_of(node):
        for other in graph["nodes"]:
            for far in ports_of(other):
                if far.dir == port.dir:
                    continue
                args = (
                    (node_id, port.id, other["id"], far.id)
                    if port.dir == "out"
                    else (other["id"], far.id, node_id, port.id)
                )
                if can_connect(graph, *args)[0]:
                    found.add((port.id, f"{other['id']}/{far.id}"))
    return found


def test_the_fast_connect_list_equals_what_can_connect_says_for_every_pair():
    graph = _big_graph(40)
    for extra in ("fixed", "rounding", "multiply", "bonus", "compare", "condition", "factorConst"):
        node = new_node(extra, f"x_{extra}")
        graph["nodes"].append(node)
    graph["nodes"].append(new_node("tick", "tk"))
    for node_id in [n["id"] for n in graph["nodes"]]:
        assert _offered(graph, node_id) == _by_can_connect(graph, node_id), node_id


def test_node_form_on_a_399_node_graph_is_fast(client):
    _stage, _rule_set, url, _graph = _editor(client)
    graph = _big_graph(399)
    assert len(graph["nodes"]) >= 398
    start = time.perf_counter()
    resp = _post(client, url, graph, "node_form", node="s200")
    assert resp.status_code == 200 and time.perf_counter() - start < 1


def test_only_save_and_try_take_the_tournament_lock(client):
    _stage, _rule_set, url, graph = _editor(client)
    with mock.patch("core.archive_views.lock_tournament") as lock:
        for action, extra in (
            ("check", {}),
            ("node_form", {"node": "final"}),
            ("link_form", {"link": "l1"}),
            ("connect", {"from_node": "a", "from_port": "b", "to_node": "c", "to_port": "d"}),
        ):
            _post(client, url, graph, action, **extra)
        assert lock.call_count == 0
        _post(client, url, graph, "save")
        _post(client, url, graph, "try", try_run="")
        assert lock.call_count == 2


def test_the_page_holds_the_stored_hash_and_a_save_after_another_editors_is_refused(client):
    _stage, rule_set, url, graph = _editor(client)
    page = client.get(url).content.decode()
    shown = rule_set.definition
    assert f'name="base_hash" value="{content_hash(shown)}"' in page
    mine = copy.deepcopy(graph)
    set_node(mine, "fx_5", points=9)
    theirs = copy.deepcopy(graph)
    set_node(theirs, "fx_5", points=7)
    assert _post(client, url, theirs, "save").status_code == 302  # the other editor saved first
    opened_with = content_hash(shown)
    for extra in ({"base_hash": opened_with}, {"base_hash": ""}):
        resp = _post(client, url, mine, "save", **extra)
        assert resp.status_code == 400
        assert "Someone else changed this rule set since you opened it." in resp.content.decode()
    resp = client.post(url, {"action": "save", "graph": json.dumps(mine)})  # no field: refused too
    assert resp.status_code == 400
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5")["settings"]["points"] == 7
    assert _post(client, url, mine, "save").status_code == 302  # reloaded: the new hash works


def test_a_version_1_rule_set_shows_its_inputs_on_the_rules_page(client):
    stage, rule_set, _url, graph = _editor(client)
    rule_set.definition = as_version_1(graph)
    rule_set.save()
    assert any(n["type"] == "tickMap" for n in rule_set.definition["nodes"])
    expected = [n["label"] for n in model.read(rule_set.definition)["nodes"]
                if NODE_TYPES[n["type"]].kind == "input"]  # fmt: skip
    resp = client.get(
        reverse(
            "rescue:stage_rules",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
    )
    assert resp.status_code == 200
    assert [n["label"] for n in resp.context["inputs"]] == expected and expected
