import logging

from core.rule_graph import dryrun
from core.rule_graph.dryrun import problems
from core.rule_graph.nodes import NODE_FUNCS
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
