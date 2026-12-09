"""Rescue Simulation: the judge types the score and the time; the graph's limits clamp both."""

from __future__ import annotations

from rescue.rules.graph.units import whole


def observe(run_map, payload, graph):
    """``(values by bind, judge log)``; ``payload`` holds ``score``, ``minutes`` and ``seconds``."""
    score, minutes, seconds = payload["score"], payload["minutes"], payload["seconds"]
    values = {"sim.score": int(score), "sim.time": int(minutes) * 60 + int(seconds)}
    log = {"manual_entry": True, "score": score, "minutes": minutes, "seconds": seconds}
    return values, log


def limits(graph: dict) -> dict:
    """The judge form's bounds, from the nodes bound to ``sim.score`` and ``sim.time``."""
    bound = {n.get("binds"): n.get("settings") or {} for n in graph["nodes"]}
    score, time = bound.get("sim.score", {}), bound.get("sim.time", {})
    return {
        "min_score": whole(score.get("min")),
        "max_score": whole(score.get("max")),
        "max_time_seconds": whole(time.get("limit")),
    }
