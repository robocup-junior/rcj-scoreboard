"""What the editor shows about the real stages: how many rows each input gets on the maps
of the stages that use the rule set, and "Try it": a stored run (or a blank one) scored under
rules that are not saved yet."""

from __future__ import annotations

from types import SimpleNamespace

from rescue.models import RescueMap, RescueRun
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.graph.evaluate import NodeError, from_json
from rescue.rules.service import ADAPTERS, compute, stored_payload
from rescue.run_writes import InvalidJudgeLog


def stages_of(rule_set):
    return [link.stage for link in rule_set.stage_links.select_related("stage__league")]


def map_counts(rule_set, graph) -> dict[str, str]:
    """``{input node id: "6 on Main competition maps"}`` for the inputs that hold rows (tile
    items, stretches, victims); empty when no stage with maps uses the rule set."""
    stages = [s for s in stages_of(rule_set) if s.stage_type in ("line", "maze")]
    maps = list(RescueMap.objects.filter(stage__in=stages).select_related("stage"))
    if not maps:
        return {}
    totals: dict[str, int] = {}
    for run_map in maps:
        try:
            values, _log = ADAPTERS[run_map.stage.stage_type](run_map, {}, graph)
        except InvalidJudgeLog:
            continue
        for node_id, value in inputs_by_binds(graph, values).items():
            if isinstance(value, list):
                totals[node_id] = totals.get(node_id, 0) + len(value)
    names = " and ".join(sorted({s.name for s in stages}))
    return {k: f"{n} on {names} maps" if n else f"none on {names} maps" for k, n in totals.items()}


def run_choices(rule_set):
    """Pick-list choices: a blank run, then the scored runs of the stages that use the rule set,
    named "Round 2 · Team 3 · Map A · 270"."""
    runs = RescueRun.objects.filter(stage__in=stages_of(rule_set)).exclude(judge_log={})
    rows = [("", "A blank run (nothing scored)")]
    for run in runs.select_related("team", "stage", "round", "map").order_by("-id")[:40]:
        if stored_payload(run) is not None:
            parts = [
                run.round.name if run.round_id else "No round",
                run.team.name if run.team_id else "No team",
                run.map.name if run.map_id else "",
                str(run.score),
            ]
            rows.append((str(run.pk), " · ".join(p for p in parts if p)))
    return rows


def _number(value) -> str:
    if isinstance(value, dict):  # an exact fraction, stored as {"n", "d"}
        return f"{from_json(value):.3f}".rstrip("0").rstrip(".")
    return str(value)


def _shown(entry) -> str:
    if entry is None:
        return ""
    if entry["kind"] == "factor":
        return f"\u00d7 {_number(entry['value'])}"
    return _number(entry["value"])


def try_it(rule_set, graph, run_pk) -> dict | None:
    """The run scored under ``graph``: ``score``, ``stored`` (what the run has now) and
    ``rows`` of ``(label, before, after)`` for every item that scored in either; None when the
    rule set has no stage to take a map from."""
    stages = stages_of(rule_set)
    if not stages:
        return None
    run = None
    if run_pk:
        run = (
            RescueRun.objects.filter(pk=run_pk, stage__in=stages)
            .select_related("map", "stage", "team", "round")
            .first()
        )
    payload = stored_payload(run) if run else None
    if payload is None:
        stage = stages[0]
        run_map = (
            RescueMap.objects.filter(stage=stage).first()
            if stage.stage_type != "simulation"
            else None
        )
        if stage.stage_type != "simulation" and run_map is None:
            return None
        run = SimpleNamespace(stage=stage, map=run_map, score=None, judge_log={})
        payload = {"score": 0, "minutes": 0, "seconds": 0} if run_map is None else {}
    try:
        fields = compute(run, payload, graph)
    except InvalidJudgeLog, NodeError, KeyError, IndexError:
        return {"error": "These rules cannot score that run yet."}
    now = {b["node"]: b for b in fields["judge_log"]["breakdown"]}
    # Entries of a run scored by the old engine have no "node": nothing to compare with.
    before = {b["node"]: b for b in (run.judge_log or {}).get("breakdown", []) if "node" in b}
    rows = [
        {
            "label": (now.get(k) or before[k])["label"],
            "before": _shown(before.get(k)),
            "after": _shown(now.get(k)),
            "changed": _shown(before.get(k)) != _shown(now.get(k)),
        }
        for k in [*before, *(k for k in now if k not in before)]
    ]
    return {
        "score": fields["score"],
        "stored": run.score,
        "rows": rows,
        "has_before": bool(before),
    }
