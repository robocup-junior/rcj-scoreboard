import pytest

from rescue.rules.adapters import simulation
from rescue.tests.graph_builder import GraphBuilder

pytestmark = pytest.mark.django_db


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
