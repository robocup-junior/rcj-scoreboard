"""Rescue Simulation: the judge types the score and the time; the rules clamp both."""

from __future__ import annotations

from rescue.rules.engine import Observations


def observe(run_map, payload, rules):
    """``(observations, judge log)``; ``payload`` holds ``score``, ``minutes`` and ``seconds``."""
    score, minutes, seconds = payload["score"], payload["minutes"], payload["seconds"]
    obs = Observations(
        inputs={"manual_score": int(score)}, time_seconds=int(minutes) * 60 + int(seconds)
    )
    log = {"manual_entry": True, "score": score, "minutes": minutes, "seconds": seconds}
    return obs, log
