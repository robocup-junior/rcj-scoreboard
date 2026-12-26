"""Numbers and Final values stay small: a node that grows past 40 digits, or a Final that the run
columns cannot hold, is refused with a sentence naming the node, never a hang, a 500 or an IntegrityError."""

import pytest

from core.rule_graph import dryrun
from core.rule_graph.check import check, errors
from core.rule_graph.dryrun import graph_problems
from core.rule_graph.evaluate import NodeError, evaluate
from core.rule_graph.units import MAX_DIGITS, parse_decimal
from core.tests.factories import UserFactory
from rescue.rules import preview, rescore
from rescue.rules.service import rule_set_for
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.rules_helpers import rules_stage, scored_run, use_definition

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
    assert errors(check(graph)) == []  # the check does not run the graph
    (problem,) = [p for p in graph_problems(graph) if p.code == "dry-run"]
    assert problem.nodes == ["p0"] and "“Power 0”" in problem.message
    for strict in (True, False):
        with pytest.raises(NodeError, match="“Power 0” is too large") as caught:
            evaluate(graph, {}, strict=strict)
        assert caught.value.node_id == "p0"
    assert [p.nodes for p in dryrun.problems(graph)] == [["p0"]]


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


def test_re_scoring_and_try_say_the_rules_cannot_score_the_run_never_500(client):
    stage = rules_stage()
    run = scored_run(stage)
    rule_set = rule_set_for(stage)
    b = GraphBuilder("line", "Too big")
    b.add("n", "number", "A trillion", value="1000000000000")
    b.link("n.value", "final.score")
    use_definition(stage, b.graph)
    (row,) = rescore.plan(stage)
    assert row.new is None
    assert row.why.startswith("The rules cannot score this run: ")
    assert (
        "“Final score” gives a score of" in row.why
    )  # the node and the problem, not only the verdict
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    run.refresh_from_db()
    assert run.score == 25
    tried = preview.try_it(rule_set, b.graph, str(run.pk))
    assert "“Final score” gives a score of" in tried["error"]
