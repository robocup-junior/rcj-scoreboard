"""Numbers and Final values stay small: a node that grows past 40 digits, or a Final that the run
columns cannot hold, is refused with a sentence naming the node, never a hang, a 500 or an IntegrityError."""

import json
import time

import pytest

from rescue.models import RescueRun
from rescue.rules import preview, rescore
from rescue.rules.graph import dryrun
from rescue.rules.graph.check import check, errors
from rescue.rules.graph.dryrun import graph_problems
from rescue.rules.graph.evaluate import NodeError, evaluate
from rescue.rules.graph.units import MAX_DIGITS, parse_decimal
from rescue.rules.service import NoRuleSet, rule_set_for, score_run
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.test_judging_simulation import (
    _judge_url as sim_judge_url,
)
from rescue.tests.test_judging_simulation import _simulation_run, _simulation_stage
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_storage import _use_definition
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db


def _chained_powers(count=3) -> dict:
    b = GraphBuilder("line", "Growth")
    b.add("ten", "number", "Ten", value="10")
    b.add("big", "number", "Thousand", value="1000")
    previous = "ten.value"
    for i in range(count):
        b.add(f"p{i}", "power", f"Power {i}")
        b.link(previous, f"p{i}.base")
        b.link("big.value", f"p{i}.exponent")
        previous = f"p{i}.out"
    b.add("r", "round")
    b.link(previous, "r.in")
    b.link("r.out", "final.score")
    return b.graph


def test_three_chained_powers_are_refused_quickly_naming_a_node_everywhere():
    graph = _chained_powers()
    start = time.perf_counter()
    assert errors(check(graph)) == []  # the check does not run the graph
    (problem,) = [p for p in graph_problems(graph) if p.code == "dry-run"]
    assert problem.nodes == ["p0"] and "“Power 0”" in problem.message
    for strict in (True, False):
        with pytest.raises(NodeError, match="“Power 0” is too large") as caught:
            evaluate(graph, {}, strict=strict)
        assert caught.value.node_id == "p0"
    assert [p.nodes for p in dryrun.problems(graph)] == [["p0"]]
    assert time.perf_counter() - start < 2  # it used to run for minutes


def test_a_product_that_outgrows_the_limit_is_refused_after_the_last_step_that_fits():
    b = GraphBuilder("line", "Products")
    big = "9" * (MAX_DIGITS - 1)
    b.add("a", "number", "A", value=big)
    b.add("c", "number", "C", value=big)
    b.add("m", "multiply", "Times")
    b.many(["a.value", "c.value"], "m.factors")
    b.add("r", "round")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    with pytest.raises(NodeError, match="“Times” is too large"):
        evaluate(b.graph, {})
    b.add("s", "add", "Plus")  # a sum of two numbers that fit still fits
    b.many(["a.value", "c.value"], "s.terms")
    assert evaluate(_without(b.graph, "m"), {}).score == 0


def _without(graph, node_id):
    graph = json.loads(json.dumps(graph))
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != node_id]
    graph["links"] = [
        x for x in graph["links"] if node_id not in (x["from"]["node"], x["to"]["node"])
    ]
    return graph


def test_a_fraction_that_grows_is_refused_by_its_denominator_too():
    """1/10 to the 41st power has the numerator 1 and 42 digits in the denominator: only the check of
    the denominator (``check_size``) refuses it, the Power node's pre-check on the bits does not."""
    b = GraphBuilder("line", "Fractions")
    b.add("n", "number", "Tenth", value="0.1")
    b.add("e", "number", "Many", value="41")
    b.add("p", "power", "Powered")
    b.link("n.value", "p.base")
    b.link("e.value", "p.exponent")
    b.add("r", "round")
    b.link("p.out", "r.in")
    b.link("r.out", "final.score")
    with pytest.raises(NodeError, match="“Powered” is too large"):
        evaluate(b.graph, {})


def test_numbers_and_lookup_lists_have_a_size_limit():
    assert parse_decimal("9" * MAX_DIGITS) == 10**MAX_DIGITS - 1
    for text in ("9" * (MAX_DIGITS + 1), "1" + "0" * MAX_DIGITS, 10**MAX_DIGITS):
        with pytest.raises(ValueError, match="digits"):
            parse_decimal(text)
    b = GraphBuilder("line", "Limits")
    b.add("n", "number", "Huge", value="1" * 60)
    b.add("l", "lookup", "Long", values=list(range(1001)))
    found = {(p.code, tuple(p.nodes)) for p in check(b.graph)}
    assert ("number-value", ("n",)) in found and ("setting-type", ("l",)) in found
    b.add("ok", "lookup", "Fine", values=list(range(1000)))
    assert ("setting-type", ("ok",)) not in {(p.code, tuple(p.nodes)) for p in check(b.graph)}


def _negative_time():
    b = GraphBuilder("simulation", "Negative time")
    b.add("t", "time", "Time", binds="sim.time")
    b.add("ten", "number", "Ten", value="10")
    b.add("left", "subtract", "Time left")
    b.link("ten.value", "left.a")
    b.link("t.time", "left.b")
    b.link("left.out", "final.time")
    b.add("none", "number", "Nothing", value="0")
    b.link("none.value", "final.score")
    return b.graph


def _huge_score():
    b = GraphBuilder("simulation", "Huge score")
    b.add("t", "time", "Time", binds="sim.time")
    b.add("n", "number", "A trillion", value="1000000000000")
    b.link("n.value", "final.score")
    return b.graph


def _overflowing_score():
    """Passes the check and the dry run (a 1 second run scores 10**8), but a 62 second run overflows."""
    b = GraphBuilder("simulation", "Overflowing score")
    b.add("t", "time", "Time", binds="sim.time")
    b.add("k", "number", "A hundred million", value="100000000")
    b.add("m", "multiply", "Times")
    b.many(["t.time", "k.value"], "m.factors")
    b.add("r", "round")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    return b.graph


@pytest.mark.parametrize("make", [_negative_time, _huge_score], ids=["negative-time", "huge-score"])
def test_a_final_the_run_columns_cannot_hold_is_refused_naming_final(make):
    with pytest.raises(NodeError, match=r"“Final score” gives a (time|score) of") as caught:
        evaluate(make(), {"t": 600})
    assert caught.value.node_id == "final"
    assert evaluate(_negative_time(), {"t": 4}).time_seconds == 6
    assert evaluate(_negative_time(), {}).time_seconds == 10  # an unrecorded time is 0 here
    edges = [(0, 0), (2**31 - 1, 2**31 - 1)]
    for score, raw in edges:
        b = GraphBuilder("line", "Edges")
        b.add("s", "number", "S", value=str(score))
        b.add("r", "number", "R", value=str(raw))
        b.link("s.value", "final.score")
        b.link("r.value", "final.raw")
        result = evaluate(b.graph, {})
        assert (result.score, result.raw_score) == (score, raw)


def test_the_editor_refuses_a_final_out_of_range_in_save_and_try(client):
    _stage, _rule_set, url, _graph = _editor(client)
    graph = _huge_score()
    graph["league"] = "line"
    for action in ("save", "try"):
        resp = _post(client, url, graph, action)
        assert resp.status_code == 400
        messages = [p["message"] for p in resp.context["problems"]]
        assert any("“Final score” gives a score of" in m for m in messages), messages


def test_a_judge_save_under_rules_the_run_breaks_says_so_and_stores_nothing(client):
    stage = _simulation_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    for make, post in (
        (_overflowing_score, {"score": 3, "minutes": 1, "seconds": 2}),
        (_negative_time, {"score": 3, "minutes": 1, "seconds": 20}),
    ):
        _use_definition(stage, make())
        run = _simulation_run(stage, status=RescueRun.Status.PENDING)
        resp = client.post(sim_judge_url(tournament, stage.league, stage, run), post, follow=True)
        assert resp.status_code == 200 and b"The rules cannot score this run:" in resp.content
        assert b"no scoring rules yet" not in resp.content
        run.refresh_from_db()
        assert run.status == RescueRun.Status.PENDING and run.score != 6_200_000_000
    with pytest.raises(NoRuleSet, match="“Final score” gives a time of -70"):
        score_run(run, {"score": 3, "minutes": 1, "seconds": 20})


def test_re_scoring_and_try_say_the_rules_cannot_score_the_run_never_500(client):
    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    b = GraphBuilder("line", "Too big")
    b.add("n", "number", "A trillion", value="1000000000000")
    b.link("n.value", "final.score")
    _use_definition(stage, b.graph)
    (row,) = rescore.plan(stage)
    assert row.new is None
    assert row.why.startswith("The rules cannot score this run: ")
    assert (
        "“Final score” gives a score of" in row.why
    )  # the node and the problem, not only the verdict
    assert rescore.apply(stage) == 0
    run.refresh_from_db()
    assert run.score == 25
    tried = preview.try_it(rule_set, b.graph, str(run.pk))
    assert "“Final score” gives a score of" in tried["error"]
