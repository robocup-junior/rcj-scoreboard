"""A league's document score: the weighted sum of its counting documents' normalized scores.

Each counting document (``counts_toward_ranking``, on, scored) has a ``ranking_weight`` in
percent; the weights of a league add up to 100. A league with exactly one counting document
needs no weight: it is 100. How much the document score is worth in the league's ranking is
the sport's own setting (Rescue: its 20% of the stage ranking, Soccer: "documents are worth N
points" in the award ranking).
"""

from decimal import Decimal

from documents.models import Document
from documents.review import compute_material_scores, material_max_points

#: How far the weights may be from 100 (they are typed with two decimals).
TOLERANCE = Decimal("0.01")


def counting_of(documents) -> list[Document]:
    """Of ``documents`` (one league's), those that feed its ranking: on, scored and counting."""
    return [
        d
        for d in documents
        if d.counts_toward_ranking
        and d.enabled
        and d.requirement != Document.Requirement.OFF
        and not d.is_unscored
    ]


def counting_documents(league) -> list[Document]:
    return counting_of(Document.objects.filter(league=league).order_by("order", "id"))


def effective_weights(counting) -> dict[int, Decimal]:
    """``{document pk: weight in percent}`` of the counting documents: a lone one is 100."""
    if len(counting) == 1:
        return {counting[0].pk: Decimal(100)}
    return {
        d.pk: d.ranking_weight if d.ranking_weight is not None else Decimal(0) for d in counting
    }


def weight_problems(documents) -> list[str]:
    """What is wrong with the weights of one league's ``documents`` (empty: nothing). Several
    counting documents each need a weight and the weights add up to 100."""
    counting = counting_of(documents)
    if not counting:
        return []
    problems = []
    if len(counting) > 1:
        problems += [f"{d.name} has no weight." for d in counting if d.ranking_weight is None]
    total = sum(effective_weights(counting).values(), Decimal(0))
    if abs(total - 100) > TOLERANCE:
        problems.append(f"Weights add up to {total.normalize():f}%, must be 100%.")
    return problems


def validate_weights(league) -> list[str]:
    """``weight_problems`` of the league's documents."""
    return weight_problems(Document.objects.filter(league=league))


def normalized_percent(config: Document, entry: dict) -> Decimal:
    """One team's score of ``config`` on a 0-100 scale. Normalized documents score 0-1 against
    the league's best (1 is 100%); absolute ones are a share of their maximum points."""
    if config.score_mode == Document.ScoreMode.ABSOLUTE:
        maximum = material_max_points(config)
        return entry["score"] / maximum * 100 if maximum else Decimal(0)
    return entry["score"] * 100


def league_document_score(league, scores=None) -> dict[int, Decimal]:
    """``{team_id: 0-100}``: sum of weight/100 x normalized score over the counting documents. A
    team without a score for a document gets 0 for it. ``scores`` is ``{document pk:
    compute_material_scores(...)}`` when the caller has them already."""
    documents = counting_documents(league)
    weights = effective_weights(documents)
    total = {pk: Decimal(0) for pk in league.teams.values_list("pk", flat=True)}
    for config in documents:
        entries = scores[config.pk] if scores else compute_material_scores(config)
        for team_id, entry in entries.items():
            total[team_id] += weights[config.pk] / 100 * normalized_percent(config, entry)
    return total
