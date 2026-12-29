"""Binds: which judge or map value fills which input node of a rule graph."""

from __future__ import annotations

from core.rule_graph import model as graph_model

LINE_ITEMS = ("gap", "speedbump", "intersection", "ramp", "obstacle", "seesaw")
MAZE_ITEMS = ("checkpoint", "speedbump", "ramp", "steps")

BINDS: dict[str, dict[str, str]] = {
    "line": {
        **{f"line.items.{kind}": "ticks" for kind in LINE_ITEMS},
        "line.stretches": "list",
        "line.last_stretch": "list",
        "line.lops_evac": "count",
        "line.lops_total": "count",
        "line.live_victims": "count",
        "line.victims": "list",
        "line.exit": "tick",
        "line.showed_up": "tick",
    },
    "maze": {
        **{f"maze.items.{kind}": "ticks" for kind in MAZE_ITEMS},
        "maze.blue": "list",
        "maze.victims": "list",
        "maze.lops": "count",
        "maze.misidentifications": "count",
        "maze.exit": "tick",
    },
    "simulation": {"sim.score": "count", "sim.time": "time"},
}


def map_count(value) -> int:
    """Any value as a count of at least 0; junk is 0."""
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


def inputs_by_binds(graph: dict, values: dict[str, object]) -> dict[str, object]:
    """Node id -> value for each input node whose bind is in ``values`` and fits its league."""
    league = BINDS.get(graph.get("league"), {})
    return {
        n["id"]: values[n["binds"]]
        for n in graph["nodes"]
        if n.get("binds") in league and n["binds"] in values
    }


graph_model.BINDS.update(BINDS)  # the shared graph check and editor read them from there
