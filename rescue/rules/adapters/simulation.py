"""Rescue Simulation: the judge types the score and the time; the graph's limits clamp both."""

from __future__ import annotations


def observe(run_map, payload, graph):
    """``(values by bind, judge log)``; ``payload`` holds ``score``, ``minutes`` and ``seconds``."""
    score, minutes, seconds = payload["score"], payload["minutes"], payload["seconds"]
    values = {"sim.score": int(score), "sim.time": int(minutes) * 60 + int(seconds)}
    log = {"manual_entry": True, "score": score, "minutes": minutes, "seconds": seconds}
    return values, log


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def limits(graph: dict) -> dict:
    """The judge form's bounds, from the nodes bound to ``sim.score`` and ``sim.time``."""
    bound = {n.get("binds"): n.get("settings") or {} for n in graph["nodes"]}
    score, time = bound.get("sim.score", {}), bound.get("sim.time", {})
    return {
        "min_score": _whole(score.get("min")),
        "max_score": _whole(score.get("max")),
        "max_time_seconds": _whole(time.get("limit")),
    }
