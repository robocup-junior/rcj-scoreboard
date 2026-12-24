"""The maximum score of a map: a perfect run (spec D59).

:func:`perfect_inputs` is the judge log (v2, :mod:`rescue.judge.log`) of a run in which everything
the map holds succeeded: every element passage, victim and checkpoint is done, nothing lacks
progress, every stretch counts, the exit bonus is reached, every victim of the map is rescued. :func:`maximum_score` runs
it through :func:`rescue.judge.values.build_values` and the rule graph's evaluator, the code a judge's
run goes through, so the builder's number is the one a judge's perfect run would earn. Only the map
builder uses it: the judge page has no "tick everything" any more (D125).
A Line map's hazards come from its route (:mod:`rescue.maps.line_route`): once per direction.

Calls the number rests on:

* **No time is counted** (no clock): a rule that pays for time left reads it as 0.
* **Evacuation victims:** every live and dead victim the map lists is rescued, live ones first, each
  put where it earns most.
* **No evacuation zone** (no entrance on a Line map, D80): the map's victim counts are ignored (no
  victim is rescued and the live count is 0, so no multiplier), and the exit bonus (the tick bound to
  ``line.exit``, leaving the zone) is not reached. Lack of progress is 0 as everywhere; the other
  ticks (a finish-square tick, showing up) are done.
* **The judge's own numbers take the value that earns most**, found by scoring that one row alone
  (smallest value on a tie): lack of progress 0, a Maze victim's rescue kits as many as the rules
  pay for its state, a blue tile visited once, a stretch's attempt number the best one.
* **Counts the judge enters in the panel are 0**; ticks are done.
"""

from __future__ import annotations

from core.rule_graph.catalogue import list_fields
from core.rule_graph.evaluate import NodeError, evaluate
from core.rule_graph.model import GraphFormatError
from rescue.judge.log import VERSION, InvalidJudgeLog, field_bounds
from rescue.judge.rows import Placed
from rescue.judge.values import build_values, exit_ticks, map_count, row_ids
from rescue.maps.model import has_zone
from rescue.rules.layout.starter import INPUT_TYPES

#: The most a judge-entered count is tried up to (the rules cap far below it: 2 rescue kits, 4 tries).
TRY_UP_TO = 3
JUDGE_SIDES = ("judge", "judge-on-map")


class MaximumScoreError(Exception):
    """The rule graph cannot score the perfect run (a node errors, or the layout does not fit)."""


def _ticks(placed: Placed, node_id: str) -> dict:
    return {row["id"]: True for row in placed.of_input(node_id)}


def _list_entry(spec: dict, node: dict, ids: list[str] | None, doc: dict):
    """The perfect entry of a list input: its rows with the judge's ticks done (a list entered by
    the judge: one row per victim the map holds, by the entry's ``limit``)."""
    ticks = {
        key: True
        for key, field in ((f["key"], f) for f in list_fields(node))
        if field["kind"] == "tick" and (spec.get("fields") or {}).get(key) in JUDGE_SIDES
    }
    if ids is None:
        rows = []
        for key, options in (spec.get("limit") or {}).items():
            for option, counted in options.items():
                rows += [{key: option, **ticks} for _ in range(map_count(doc, counted))]
        return rows
    return {row_id: dict(ticks) for row_id in ids} if ticks else {}


def perfect_inputs(layout: dict, graph: dict, doc: dict | None, *, entry: bool = False) -> dict:
    """The judge log (v2) of a perfect run of ``doc`` (a map document; None: a league without a
    map) under the rule ``graph`` and its ``layout``. ``entry``: Line Entry. Raises
    :class:`MaximumScoreError` when the layout does not fit the graph or the map."""
    league = graph.get("league", "")
    placed = Placed(league, doc, layout.get("inputs") or {}, entry=entry)
    nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
    try:
        ids = row_ids(layout, graph, doc, entry=entry)
        exits = exit_ticks(nodes, placed.types)
        inputs: dict = {}
        for node_id, spec in (layout.get("inputs") or {}).items():
            node, enter = nodes.get(node_id), spec.get("enter")
            if node is None:
                continue
            match node["type"]:
                case "ticks" | "tick" if enter == "map":
                    inputs[node_id] = _ticks(placed, node_id)
                case "tick" if enter in ("panel", "flow"):
                    # leaving the zone needs a zone to leave
                    inputs[node_id] = node_id not in exits or bool(doc and has_zone(doc))
                case "count" | "capped" if enter == "panel":
                    inputs[node_id] = 0
                case "list":
                    inputs[node_id] = _list_entry(spec, node, ids.get(node_id), doc or {})
        _best_judged_numbers(layout, graph, doc, inputs, nodes, ids, entry)
    except InvalidJudgeLog as error:
        raise MaximumScoreError("The judge layout does not fit the rules or the map.") from error
    return {
        "v": VERSION,
        "start": {},
        "clock": {},
        "inputs": inputs,
        "controls": {},
        "events": [],
    }


def _best_judged_numbers(layout, graph, doc, inputs, nodes, ids, entry) -> None:
    """Fill the judge-entered counts and choices of the list rows with what scores most, one row
    alone at a time (rows with the same map values share the answer)."""
    values = build_values(layout, graph, doc, inputs, entry=entry, all_reached=True)
    for node_id, node in nodes.items():
        spec = (layout.get("inputs") or {}).get(node_id) or {}
        if node["type"] != "list":
            continue
        tuned = [
            f
            for f in list_fields(node)
            if (spec.get("fields") or {}).get(f["key"]) in JUDGE_SIDES
            and f["kind"] in ("count", "capped", "choice")
        ]
        row_of = ids.get(node_id)  # None: the judge adds the rows (a list, in order)
        best: dict = {}
        for i, row in enumerate(values.get(node_id, ())):
            entered = inputs[node_id][i] if row_of is None else None
            for field in tuned:
                key = field["key"]
                if entered is not None and key in entered:
                    continue  # the map's limit already fixed it (a victim's kind)
                seen = (node_id, key, tuple(sorted((k, v) for k, v in row.items() if k != key)))
                if seen not in best:
                    best[seen] = _probe(graph, node_id, row, field)
                row[key] = best[seen]
                if entered is None:
                    entered = inputs[node_id].setdefault(row_of[i], {})
                entered[key] = best[seen]


def _probe(graph: dict, node_id: str, row: dict, field: dict):
    """The value of ``field`` that makes ``row`` alone score most (the first on a tie)."""
    if field["kind"] == "choice":
        candidates = [o["key"] for o in field.get("options") or ()]
    else:
        low, high = field_bounds(field)
        candidates = range(low or 0, (TRY_UP_TO if high is None else min(high, TRY_UP_TO)) + 1)
    best, best_score = None, None
    for candidate in candidates:
        try:
            score = evaluate(graph, {node_id: [{**row, field["key"]: candidate}]}).score
        except (NodeError, GraphFormatError) as error:
            raise MaximumScoreError(str(error)) from error
        if best_score is None or score > best_score:
            best, best_score = candidate, score
    return best


def maximum_score(rule_set, doc: dict | None) -> dict | None:
    """``{"score", "breakdown"}`` of a perfect run of ``doc`` under ``rule_set`` (a
    ``RescueRuleSet``): what :func:`perfect_inputs` earns through ``build_values`` and the graph.
    None for no rule set, a league without a map, or a map of another league than the rules'.
    Raises :class:`MaximumScoreError` for rules that cannot score it."""
    if rule_set is None or doc is None:
        return None
    graph = rule_set.definition
    if graph.get("league") not in ("line", "maze") or graph.get("league") != doc["league"]:
        return None
    layout, entry = rule_set.effective_layout(), rule_set.variant == "entry"
    log = perfect_inputs(layout, graph, doc, entry=entry)
    try:
        values = build_values(layout, graph, doc, log["inputs"], entry=entry, all_reached=True)
        result = evaluate(graph, values)
    except InvalidJudgeLog as error:
        raise MaximumScoreError("The judge layout does not fit the rules or the map.") from error
    except (NodeError, GraphFormatError) as error:
        raise MaximumScoreError(str(error)) from error
    return {"score": result.score, "breakdown": result.breakdown}
