import pytest

from rescue.rules.adapters import line, maze, simulation
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.graph import model
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.test_judging_line import _line_tile, _map_with_two_checkpoints
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition

pytestmark = pytest.mark.django_db


def _line_graph(**binds):
    g = GraphBuilder("line", "t")
    kinds = {
        "stretches": "list",
        "last_stretch": "list",
        "lops_evac": "count",
        "lops_total": "count",
        "victims": "list",
        "exit": "tick",
        "live_victims": "count",
    }
    for name, kind in kinds.items():
        g.add(name, kind, binds=f"line.{name}")
    g.add("ramp", "ticks", binds="line.items.ramp")
    return g.graph


def _map(**extra):
    definition = _map_with_two_checkpoints()
    definition["victims"] = {"live": 2, "dead": 1}
    definition.update(extra)
    return RescueMapFactory(definition=definition)


def _observe(payload, run_map=None, graph=None):
    graph = graph or _line_graph()
    values, _ = line.observe(run_map or _map(), payload, graph)
    return values, inputs_by_binds(graph, values)


def test_line_inputs_follow_the_binds_of_the_graph():
    payload = {
        "tiles": {"1": ["checkpoint"]},
        "LoPs": [2, 0, 1],
        "rescueOrder": [
            {"victimType": "DEAD", "zoneType": "RED"},
            {"victimType": "LIVE", "zoneType": "GREEN"},
        ],
        "exitBonus": True,
    }
    _, by_node = _observe(payload)
    assert by_node["stretches"] == [
        {"tiles": 1, "reached": True, "lop": 2},
        {"tiles": 3, "reached": False, "lop": 0},
    ]
    assert by_node["last_stretch"] == [{"tiles": 0, "lop": 1}]
    assert by_node["victims"] == [
        {"kind": "dead", "zone": "red"},
        {"kind": "live", "zone": "green"},
    ]
    assert by_node["exit"] is True and by_node["live_victims"] == 2
    assert by_node["ramp"] == []


def test_the_evacuation_slot_is_in_its_stretch_row_and_in_the_evac_input_and_counted_once_in_the_total():
    # EvacuationAreaLoPIndex is 1: the second stretch's own slot.
    _, by_node = _observe({"LoPs": [0, 4, 0]})
    assert by_node["stretches"][1]["lop"] == 4
    assert by_node["lops_evac"] == 4
    assert by_node["lops_total"] == 4


def test_unbound_and_foreign_binds_get_no_value():
    g = GraphBuilder("line", "t")
    g.add("free", "tick", binds="")
    g.add("foreign", "tick", binds="maze.exit")
    g.add("mine", "tick", binds="line.exit")
    values, _ = line.observe(_map(), {"exitBonus": True}, g.graph)
    assert inputs_by_binds(g.graph, values) == {"mine": True}


def test_a_bind_on_the_wrong_node_type_is_cleared_with_a_sentence():
    g = GraphBuilder("line", "t")
    g.add("c", "count", binds="line.exit")
    g.add("ok", "tick", binds="line.exit")
    g.add("other", "tick", binds="sim.score")
    notes = model.normalize_binds(g.graph)
    assert len(notes) == 2
    binds = {n["id"]: n["binds"] for n in g.graph["nodes"] if "binds" in n}
    assert binds["c"] == "" and binds["other"] == "" and binds["ok"] == "line.exit"


def test_a_line_entry_run_collapses_ramp_tiles_into_one_ramp():
    definition = {
        "tiles": {f"{i},0,0": _line_tile(i, [i], ramp=True) for i in range(3)},
        "victims": {"live": 0, "dead": 0},
        "EvacuationAreaLoPIndex": 0,
    }
    run_map = RescueMapFactory(definition=definition)
    graph = _line_graph()
    assert len(line.observe(run_map, {}, graph, entry=True)[0]["line.items.ramp"]) == 1
    assert len(line.observe(run_map, {}, graph)[0]["line.items.ramp"]) == 3


def test_a_tile_with_two_of_a_weighted_item_gives_two_rows_on_the_one_mark_and_a_gap_one():
    tile = _line_tile(0, [0], intersections=2)
    tile["tileType"]["gaps"] = 2
    tile["items"]["speedbumps"] = 2
    tile["items"]["obstacles"] = 2
    tile["tileType"]["seesaw"] = 2
    definition = {"tiles": {"0,0,0": tile}, "victims": {"live": 0, "dead": 0}}
    run_map = RescueMapFactory(definition=definition)
    done = {"tiles": {"0": ["intersection", "gap", "obstacle", "seesaw", "speedbump"]}}
    for payload, ticked in ((done, True), ({}, False)):
        values, _ = line.observe(run_map, payload, _line_graph())
        for kind, rows in (("intersection", 2), ("obstacle", 2), ("seesaw", 2), ("gap", 1)):
            assert values[f"line.items.{kind}"] == [{"done": ticked}] * rows, kind
        assert values["line.items.speedbump"] == [{"done": ticked}]


@pytest.mark.parametrize("junk", [-3, "x", None, 10**18, 2.7])
def test_junk_payloads_still_clean_to_whole_numbers(junk):
    values, _ = line.observe(_map(), {"LoPs": [junk, junk, junk]}, _line_graph())
    for row in values["line.stretches"] + values["line.last_stretch"]:
        assert isinstance(row["lop"], int) and row["lop"] >= 0
    assert isinstance(values["line.lops_total"], int) and values["line.lops_total"] >= 0
    assert values["line.lops_evac"] >= 0


def test_maze_victim_rows_carry_type_state_kits_and_tile_type():
    run_map = RescueMazeMapFactory(definition=_cms_maze_map_definition())
    payload = {
        "tiles": {
            "1,1,0": {"scored_checkpoint": True},
            "3,1,0": {
                "is_linear": True,
                "scored_victims": {"top": True},
                "rescue_kits": {"top": 2},
            },
        },
        "LoPs": 2,
    }
    values, log = maze.observe(run_map, payload, GraphBuilder("maze", "t").graph)
    assert values["maze.victims"] == [
        {"type": "smiley", "state": "harmed", "scored": True, "tile": "linear", "kits": 2}
    ]
    assert values["maze.items.checkpoint"] == [{"done": True}]
    assert values["maze.lops"] == 2 and log["LoPs"] == 2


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
    values, log = simulation.observe(None, {"score": 5, "minutes": 2, "seconds": 3}, g.graph)
    assert values == {"sim.score": 5, "sim.time": 123} and log["manual_entry"]
