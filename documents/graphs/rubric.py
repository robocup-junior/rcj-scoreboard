"""A document's or interview's scores through its scoring graph.

The providers read each team's judges' scores and penalty; the graph (``core.rule_graph``)
combines them.
"""

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction

from core.rule_graph import model
from core.rule_graph.check import check, errors
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled
from documents.models import Document
from documents.scoring import is_scored, question_top, rubric_questions, submitted_reviews
from interviews.models import InterviewQuestion
from interviews.scoring import counting_scores_qs

CENT = Decimal("0.01")
COMBINE = ("avg", "trim", "median")


def _fraction(value) -> Fraction:
    return Fraction(str(value))


def points(value: Fraction) -> Decimal:
    """A score to 0.01, half to even as ``Decimal.quantize`` did (``round`` of a Fraction is)."""
    rounded = round(value, 2)
    return (Decimal(rounded.numerator) / Decimal(rounded.denominator)).quantize(CENT)


def kind_of(item) -> str:
    return "document" if isinstance(item, Document) else "interview"


def usable_definition(item, graph=None) -> dict:
    """``graph``, else the item's own graph, else the bundled one; a stored graph that does not
    pass the check falls back to the bundled one so judging never fails on a bad graph."""
    definition = graph
    if definition is None and item.scoring_graph_id:
        definition = item.scoring_graph.definition
    if definition is not None:
        try:
            if not errors(check(model.read(definition))):
                return definition
        except model.GraphFormatError:
            pass
    return bundled.default_definition(kind_of(item))


def _runs(definition, form_of, percent_of, team_ids) -> dict:
    """``{team id: {input node id: value}}`` for the form and penalty nodes of the graph."""
    inputs = {"form": [], "penalty_percent": []}
    for node in definition["nodes"]:
        if node["type"] in inputs:
            inputs[node["type"]].append(node["id"])
    return {
        team_id: {
            **dict.fromkeys(inputs["form"], form_of(team_id)),
            **dict.fromkeys(inputs["penalty_percent"], percent_of(team_id)),
        }
        for team_id in team_ids
    }


def _form(tops, maximum, score_maps) -> dict:
    """The judges' scores of one team: per question the filled-in scores and the question's top."""
    return {
        "questions": [
            {
                "ratings": [_fraction(s[q]) for s in score_maps if is_scored(s.get(q))],
                "top": _fraction(top),
            }
            for q, top in tops.items()
        ],
        "max": _fraction(maximum),
    }


def scores_for_document(document, graph=None, node_outputs=None) -> dict:
    """``{team_id: {"score", "reviewed", "max_points"}}`` for every team of the league.
    ``node_outputs``: an empty dict the evaluation fills with every node's outputs per team
    (``evaluate_scores``), for ``read_breakdown``."""
    questions = rubric_questions(document)
    tops = {str(q.id): question_top(q) for q in questions}
    maximum = sum(tops.values(), Decimal(0))
    reviewed = submitted_reviews(document)
    teams = list(document.league.teams.values_list("pk", flat=True))

    def entry(team_id):
        return reviewed.get(team_id, (None, []))

    form = {
        team_id: _form(tops, maximum, [r.scores for r in entry(team_id)[1]]) for team_id in teams
    }
    definition = usable_definition(document, graph)
    runs = _runs(
        definition,
        form.__getitem__,
        lambda team_id: _fraction(getattr(entry(team_id)[0], "penalty_percent", 0)),
        teams,
    )
    return _results(
        definition, runs, maximum, "reviewed", lambda t: bool(entry(t)[1]), node_outputs
    )


def scores_for_interview(interview, graph=None) -> dict:
    """``{team_id: {"score", "scored", "max_points"}}`` for every team of the league."""
    tops = {
        str(q.pk): question_top(q)
        for q in InterviewQuestion.objects.filter(review_block__interview=interview)
    }
    maximum = sum((question_top(q) for q in rubric_questions(interview)), Decimal(0))
    by_team = defaultdict(list)
    for score in counting_scores_qs(interview):
        by_team[score.team_id].append(score.scores)
    teams = list(interview.league.teams.values_list("pk", flat=True))
    definition = usable_definition(interview, graph)
    runs = _runs(
        definition,
        lambda team_id: _form(tops, maximum, by_team.get(team_id, [])),
        lambda team_id: Fraction(0),
        teams,
    )
    return _results(definition, runs, maximum, "scored", lambda t: bool(by_team.get(t)))


def _results(definition, runs, maximum, flag, has_scores, node_outputs=None) -> dict:
    scores = evaluate_scores(definition, runs, node_outputs=node_outputs)
    return {
        team_id: {
            "score": points(scores[team_id]),
            flag: has_scores(team_id),
            "max_points": maximum,
        }
        for team_id in runs
    }


def read_breakdown(definition, outputs) -> dict:
    """What one team's evaluation of ``definition`` (``outputs``: its entry of ``node_outputs``)
    shows besides the score: ``averages``, the combined value of each rubric question in rubric
    order (from the first ``avg``, ``trim`` or ``median`` node), and ``before_penalty``, the score
    the ``penalty`` node was given. Each is ``None`` when the graph has no such node."""
    combine = next((n for n in definition["nodes"] if n["type"] in COMBINE), None)
    column = outputs.get(combine["id"], {}).get("value") if combine else None
    penalty = next((n for n in definition["nodes"] if n["type"] == "penalty"), None)
    before = None
    for link in definition["links"] if penalty else []:
        if link["to"] == {"node": penalty["id"], "port": "score"}:
            before = outputs.get(link["from"]["node"], {}).get(link["from"]["port"])
    return {
        "averages": [points(v) for v in column.values] if column is not None else None,
        "before_penalty": points(before) if before is not None else None,
    }


def breakdowns(document, graph=None) -> dict:
    """``{team_id: {"score", "reviewed", "max_points", "averages", "before_penalty"}}`` for every
    team of the league: ``scores_for_document`` and ``read_breakdown`` from one evaluation."""
    outputs = {}
    scores = scores_for_document(document, graph, outputs)
    definition = usable_definition(document, graph)
    return {
        team_id: {**row, **read_breakdown(definition, outputs[team_id])}
        for team_id, row in scores.items()
    }


def preview(item, graph=None) -> list[dict]:
    """``[{"team", "score"}]`` for the league's teams, by name, if the item used ``graph`` (a draft
    definition; ``None``: the one it has now)."""
    compute = scores_for_document if kind_of(item) == "document" else scores_for_interview
    scores = compute(item, graph)
    return [
        {"team": team, "score": scores[team.pk]["score"]}
        for team in item.league.teams.order_by("name")
    ]
