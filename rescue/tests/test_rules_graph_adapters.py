"""What is left of the league adapters: Simulation's typed score and time, and the binds registry the
graph editor and its checks read."""

import pytest

from core.rule_graph import model
from rescue.rules.adapters import simulation
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.tests.graph_builder import GraphBuilder


@pytest.mark.sweep
def test_unbound_and_foreign_binds_get_no_value():
    g = GraphBuilder("line", "t")
    g.add("free", "tick", binds="")
    g.add("foreign", "tick", binds="maze.exit")
    g.add("mine", "tick", binds="line.exit")
    assert inputs_by_binds(g.graph, {"line.exit": True, "maze.exit": False}) == {"mine": True}


@pytest.mark.sweep
def test_a_bind_on_the_wrong_node_type_is_cleared_with_a_sentence():
    g = GraphBuilder("line", "t")
    g.add("c", "count", binds="line.exit")
    g.add("ok", "tick", binds="line.exit")
    g.add("other", "tick", binds="sim.score")
    notes = model.normalize_binds(g.graph)
    assert len(notes) == 2
    binds = {n["id"]: n["binds"] for n in g.graph["nodes"] if "binds" in n}
    assert binds["c"] == "" and binds["other"] == "" and binds["ok"] == "line.exit"


def test_simulation_limits_come_from_the_bound_nodes():
    g = GraphBuilder("simulation", "t")
    g.add("score", "count", binds="sim.score", min=0, max=120)
    g.add("time", "time", binds="sim.time", limit=480)
    assert simulation.limits(g.graph) == {
        "min_score": 0,
        "max_score": 120,
        "max_time_seconds": 480,
    }
    assert simulation.limits(GraphBuilder("simulation", "t").graph) == {
        "min_score": None,
        "max_score": None,
        "max_time_seconds": None,
    }
    values, log = simulation.observe(None, {"score": 5, "minutes": 2, "seconds": 3})
    assert values == {"sim.score": 5, "sim.time": 123} and log["manual_entry"]
