import logging

import pytest

from core.rule_graph import dryrun
from core.rule_graph.dryrun import problems
from core.rule_graph.nodes import NODE_FUNCS, RuleError
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.rules_helpers import small_rules


def _scoring_graph():
    b = GraphBuilder("line", "t")
    b.add("tick", "tick")
    b.add("n", "count", max=5)
    b.add("two", "number", value="2")
    b.add("m", "multiply")
    b.many(["n.count", "two.value"], "m.factors")
    b.link("m.out", "final.score")
    return b.graph


def _divide_graph(divisor):
    b = GraphBuilder("line", "t")
    b.add("n", "count", max=5)
    b.add("d", "divide", "Share")
    b.add("r", "round")
    b.link("n.count", "d.a")
    b.link(divisor, "d.b")
    b.link("d.out", "r.in")
    b.link("r.out", "final.score")
    return b.graph


@pytest.mark.sweep
def test_a_graph_that_scores_has_no_dry_run_problem():
    assert dryrun.problems(_scoring_graph()) == []


@pytest.mark.sweep
def test_the_dry_run_names_the_node_that_divides_by_zero():
    # The unfilled sample run has count 0, so dividing by it fails in the strict dry run.
    (problem,) = dryrun.problems(_divide_graph("n.count"))
    assert (problem.level, problem.code, problem.nodes) == ("error", "dry-run", ["d"])
    assert "Share" in problem.message


@pytest.mark.sweep
def test_a_divisor_that_is_never_zero_passes():
    b = GraphBuilder("line", "t")
    b.add("three", "number", value="3")
    b.add("n", "count")
    b.add("d", "divide")
    b.add("r", "round")
    b.link("n.count", "d.a")
    b.link("three.value", "d.b")
    b.link("d.out", "r.in")
    b.link("r.out", "final.score")
    assert dryrun.problems(b.graph) == []


@pytest.mark.sweep
def test_sample_runs_cover_every_choice_of_a_list_field():
    b = GraphBuilder("line", "t")
    options = [{"key": k, "label": k} for k in ("live", "dead")]
    zones = [{"key": k, "label": k} for k in ("green", "red")]
    b.add(
        "v",
        "list",
        fields=[
            {"key": "kind", "label": "Kind", "kind": "choice", "options": options},
            {"key": "zone", "label": "Zone", "kind": "choice", "options": zones},
            {"key": "n", "label": "N", "kind": "number"},
        ],
    )
    b.add("n", "count")
    b.add("t", "time")
    b.add("m", "ticks")
    runs = dryrun.sample_runs(b.graph)
    assert {} in runs
    full = next(r for r in runs if r.get("n"))
    combos = {(row["kind"], row["zone"]) for row in full["v"]}
    assert combos == {(k, z) for k in ("live", "dead") for z in ("green", "red")}
    assert {row["n"] for r in runs for row in r.get("v", [])} == {0, 2}
    assert full["t"] == 1
    assert full["m"] == [{"done": True}, {"done": True}]


@pytest.mark.sweep
def test_sample_runs_stop_at_twelve_rows_per_list():
    b = GraphBuilder("line", "t")
    letters = [{"key": str(i), "label": str(i)} for i in range(5)]
    fields = [{"key": k, "label": k, "kind": "choice", "options": letters} for k in ("a", "b")]
    b.add("v", "list", fields=fields)
    assert all(len(r.get("v", [])) <= 12 for r in dryrun.sample_runs(b.graph))


@pytest.mark.sweep
def test_a_count_is_filled_at_its_max_or_three():
    b = GraphBuilder("line", "t")
    b.add("a", "count", max=7)
    b.add("b", "count")
    b.add("c", "capped", max=2)
    full = next(r for r in dryrun.sample_runs(b.graph) if r)
    assert (full["a"], full["b"], full["c"]) == (7, 3, 2)


@pytest.mark.sweep
def test_the_dry_run_passes_the_unfilled_run():
    b = GraphBuilder("simulation", "t")
    b.add("t", "time")
    b.add("c", "count")
    b.link("c.count", "final.score")
    b.link("t.time", "final.time")
    assert {} in dryrun.sample_runs(b.graph)
    assert dryrun.problems(b.graph) == []


def test_a_garbled_graph_gives_a_problem_not_an_exception():
    for junk in (None, "x", [], {"format": "nope"}, {"nodes": 3}):
        assert all(run == {} for run in dryrun.sample_runs(junk))
        (problem,) = dryrun.problems(junk)
        assert problem.code == "dry-run"
    loop = _scoring_graph()
    loop["nodes"].append({"id": 5, "type": "list", "settings": {"fields": "x"}})
    loop["nodes"].append({"type": ["list"]})
    assert all(p.code == "dry-run" for p in dryrun.problems(loop))


def _node_fault(monkeypatch, error):
    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setitem(NODE_FUNCS, "final", broken)


def test_an_engine_fault_in_the_dry_run_is_logged_with_its_traceback(monkeypatch, caplog):
    graph = small_rules()
    _node_fault(monkeypatch, AttributeError("oops"))
    with caplog.at_level(logging.ERROR, logger="core.rule_graph.dryrun"):
        found = problems(graph)
    assert any("AttributeError: oops" in p.message for p in found)
    assert caplog.records and all(r.exc_info for r in caplog.records)


@pytest.mark.sweep
def test_a_rule_error_in_the_dry_run_is_not_logged_as_a_fault(monkeypatch, caplog):
    graph = small_rules()
    _node_fault(monkeypatch, RuleError("gives nothing"))
    with caplog.at_level(logging.ERROR, logger="core.rule_graph.dryrun"):
        found = problems(graph)
    assert any("gives nothing" in p.message for p in found)
    assert caplog.records == []
