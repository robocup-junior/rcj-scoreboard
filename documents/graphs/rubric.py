"""A document's or interview's scores, read from the league's scoring graph.

A counting document's or interview's score is the value of its Score on its pages node in the league graph
(``documents.graphs.overall``). A document or interview the graph has no chain for (review-only,
or added since the graph was saved) is scored by the bundled chain on its own, so every item has
the same score everywhere. One evaluation covers the whole league: callers that score several
items of a league pass the one ``Evaluated`` (``overall.evaluate``) along.
"""

from decimal import Decimal
from fractions import Fraction

from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled, overall
from documents.graphs.adopt import carriers_of, item_nodes
from documents.graphs.parts import (
    DOCUMENT,
    INTERVIEW,
    Part,
    judged_input,
    question_rows,
    rubric_questions,
)
from documents.models import Document

COMBINE = ("avg", "trim", "median")


def points(value: Fraction) -> Decimal:
    """A score to 0.01, half to even as ``Decimal.quantize`` did (``round`` of a Fraction is)."""
    return Decimal(f"{round(value * 100)}E-2")  # exact: a quantize would fail from 1e26 on


def part_of(item) -> Part:
    if isinstance(item, Document):
        return Part(f"document:{item.pk}", item.name, DOCUMENT, item=item)
    return Part(f"interview:{item.pk}", item.name, INTERVIEW, item=item)


def _alone(part, team_ids):
    """The bundled chain of one item as a graph of its own, evaluated for ``team_ids``; returns
    ``(graph, outputs, judged)``."""
    questions = rubric_questions(part.item)
    graph = bundled.new_graph(part.label)
    chain = bundled.chain_for(part, question_rows(part.item, questions=questions), prefix="x")
    bundled.add_chain(graph, chain)
    graph["nodes"].append(bundled.node_of("result", "result", 9, 0))
    bundled.connect(graph, chain["score"] + ".score", "result.score")
    judged = judged_input(part, team_ids, questions=questions)
    runs = {t: {"x_item": judged.assessed[t]} for t in team_ids}
    outputs: dict = {}
    evaluate_scores(graph, runs, node_outputs=outputs)
    return graph, outputs, judged


def _source(item, evaluation):
    """``(graph, outputs, scored team ids, part, max_points)`` for ``item``: the league graph's
    when it has a Score on its pages node for the item, else the item's own bundled chain."""
    part = part_of(item)
    evaluation = evaluation or overall.evaluate(item.league)
    judged = evaluation.values.judged.get(part.key)
    # A league graph that could not be worked out has no values for the part: its own chain does.
    if judged is not None and not evaluation.error and evaluation.points(part.key) is not None:
        return evaluation.graph, evaluation.outputs, judged.scored, part, judged.max_points
    team_ids = (
        list(evaluation.values.missing)
        if evaluation is not None and evaluation.values.missing
        else list(item.league.teams.values_list("pk", flat=True))
    )
    graph, outputs, judged = _alone(part, team_ids)
    return graph, outputs, judged.scored, part, judged.max_points


def _rows(item, flag, source) -> dict:
    graph, outputs, scored, part, maximum = source
    node = next(n for n in carriers_of(graph, part.key) if n["type"] == "part_score")
    return {
        team: {
            "score": points(out[node["id"]]["score"]),
            flag: team in scored,
            "max_points": maximum,
        }
        for team, out in outputs.items()
        if node["id"] in out
    }


def scores_for_document(document, evaluation=None) -> dict:
    """``{team_id: {"score", "reviewed", "max_points"}}`` for every team of the league.
    ``evaluation``: ``overall.evaluate(league)`` when the caller already has it."""
    return _rows(document, "reviewed", _source(document, evaluation))


def scores_for_interview(interview, evaluation=None) -> dict:
    """``{team_id: {"score", "scored", "max_points"}}`` for every team of the league."""
    return _rows(interview, "scored", _source(interview, evaluation))


def _wired_from(graph, node_id, port, into):
    """The node ids that ``node_id.port`` feeds at their input ``into``."""
    return [
        link["to"]["node"]
        for link in graph["links"]
        if link["from"] == {"node": node_id, "port": port} and link["to"]["port"] == into
    ]


def read_breakdown(graph, key, outputs) -> dict:
    """What one team's evaluation shows of the chain of part ``key`` besides the score
    (``outputs``: the team's entry of the evaluation's outputs): ``averages``, the combined value
    of each rubric question in rubric order (the first Average, Trimmed average or Median the
    ``assessed`` node feeds), and ``before_penalty``, the value the Multiply fed by its on-time
    factor (the late penalty) was given before that. ``None`` when the chain has no such node."""
    item = next((n for n in item_nodes(graph, key) if n["type"] == "assessed"), None)
    by_id = {n["id"]: n for n in graph["nodes"]}
    combine = next(
        (
            by_id[node_id]
            for node_id in (_wired_from(graph, item["id"], "scores", "scores") if item else [])
            if by_id[node_id]["type"] in COMBINE
        ),
        None,
    )
    column = outputs.get(combine["id"], {}).get("value") if combine else None
    penalty = next(
        (
            node_id
            for node_id in (_wired_from(graph, item["id"], "factor", "factors") if item else [])
            if by_id[node_id]["type"] == "multiply"
        ),
        None,
    )
    before = None
    for link in graph["links"] if penalty else []:
        if (
            link["to"] == {"node": penalty, "port": "factors"}
            and link["from"]["node"] != item["id"]
        ):
            before = outputs.get(link["from"]["node"], {}).get(link["from"]["port"])
    return {
        "averages": [points(v) for v in column.values] if column is not None else None,
        "before_penalty": points(before) if before is not None else None,
    }


def breakdowns(document, evaluation=None) -> dict:
    """``{team_id: {"score", "reviewed", "max_points", "averages", "before_penalty"}}`` for every
    team of the league."""
    source = _source(document, evaluation)
    graph, outputs, _scored, part, _maximum = source
    return {
        team: {**row, **read_breakdown(graph, part.key, outputs[team])}
        for team, row in _rows(document, "reviewed", source).items()
    }
