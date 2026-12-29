"""What the editor shows about the real stages: "Try it", a stored run (or a blank one) scored
under rules that are not saved yet, and the runs it offers."""

from __future__ import annotations

from types import SimpleNamespace

from core.rule_graph.evaluate import NodeError, from_json
from rescue.judge import log as judge_log
from rescue.models import RescueMap, RescueRun
from rescue.rules.layout import model as layout_model
from rescue.rules.service import (
    NoRuleSet,
    clock_input_of,
    compute,
    score_log,
    stored_payload,
    wanted_variant,
)
from rescue.run_writes import InvalidJudgeLog


def stages_of(rule_set):
    return [link.stage for link in rule_set.stage_links.select_related("stage__league")]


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


def _shown(entry) -> str:
    """A breakdown value as text: a whole number as it is, a fraction ({"n", "d"}) to 3 decimals."""
    if entry is None:
        return ""
    value = entry["value"]
    if isinstance(value, dict):
        return f"{from_json(value):.3f}".rstrip("0").rstrip(".")
    return str(value)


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
        run = SimpleNamespace(stage=stage, map=run_map, score=None, judge_log={}, round_id=None)
        payload = {"score": 0, "minutes": 0, "seconds": 0} if run_map is None else {"v": 2}
    try:
        if judge_log.is_v2(payload):
            fields = score_log(
                run,
                payload,
                graph,
                layout_model.effective(graph, rule_set.layout),
                entry=wanted_variant(run.stage) == "entry",
                clock_input=clock_input_of(run.stage.pk, graph),
            )
        else:
            fields = compute(run, payload, graph)
    except NoRuleSet as error:  # a node that cannot score it: the sentence names the node
        return {"error": str(error)}
    except InvalidJudgeLog, NodeError, KeyError, IndexError, layout_model.LayoutFormatError:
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
