"""A league's ranking settings and the documents part of its ranking.

The Ranking page of a sport (Rescue, Soccer) sets, per league, how the counting documents
(``counts_toward_ranking``, on, scored) turn into one number per team:

- **Weighted** (default): each document is a percent of its rubric maximum, or of the league's
  best team when ``normalize_to_best`` is on. The weights of the counting documents
  (``Document.ranking_weight``) add up to 100; unset, they are equal. The part is 0 to 100.
- **Sum of points**: the counting documents' rubric points added up; no weights.

A team that has no scored document (no submitted review in any counting document) gets 0 and
is ``scored=False``: the sport's Overall marks it incomplete.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from documents.models import RankingSettings
from documents.scoring import (
    check_weights,
    compute_document_scores,
    counting_documents,
    effective_weights,
    weight_problems,
)

HUNDRED = Decimal(100)
#: The largest number a ranking point setting may take (a typo guard, far above any real use).
POINTS_LIMIT = Decimal(1000)
WEIGHTED = RankingSettings.DocumentsMode.WEIGHTED
SUM = RankingSettings.DocumentsMode.SUM


def settings_of(league) -> RankingSettings:
    """The league's ranking settings: its row, or an unsaved one holding the defaults. Always read
    from the database: a relation cache would hide a row saved a moment ago."""
    return RankingSettings.objects.filter(league=league).first() or RankingSettings(league=league)


def parse_amount(raw, *, high=None) -> Decimal | None:
    """A typed number from 0 to ``high`` (comma or point), else ``None``."""
    try:
        value = Decimal(str(raw).strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or (high is not None and value > high):
        return None
    return value.quantize(Decimal("0.01"))


@dataclass(frozen=True)
class DocumentCell:
    """One team's result in one counting document."""

    points: Decimal
    maximum: Decimal
    #: The share the weighted mode counts: of the rubric maximum, or of the league's best team.
    percent: Decimal
    reviewed: bool


@dataclass
class TeamDocuments:
    cells: list[DocumentCell]
    #: Weighted: 0 to 100. Sum of points: the points.
    value: Decimal
    #: At least one counting document has a submitted review.
    scored: bool


@dataclass
class DocumentsPart:
    documents: list
    mode: str
    normalize: bool
    #: ``{document pk: percent}``; used in the weighted mode.
    weights: dict[int, Decimal]
    teams: dict[int, TeamDocuments]
    problems: list[str] = field(default_factory=list)

    @property
    def weighted(self) -> bool:
        return self.mode == WEIGHTED

    def best(self) -> Decimal:
        """The highest team value (0 with no team)."""
        return max((t.value for t in self.teams.values()), default=Decimal(0))


def documents_part(league, settings=None, documents=None) -> DocumentsPart:
    """What the league's counting documents give every team of the league, per ``settings``
    (the league's own when omitted). ``documents``: ``counting_documents(league)`` when the
    caller already has them."""
    settings = settings or settings_of(league)
    if documents is None:
        documents = counting_documents(league)
    weights = effective_weights(league, documents)
    scores = {d.pk: compute_document_scores(d) for d in documents}
    best = {
        d.pk: max((e["score"] for e in scores[d.pk].values()), default=Decimal(0))
        for d in documents
    }
    weighted = settings.documents_mode == WEIGHTED
    teams = {}
    for team_id in league.teams.values_list("pk", flat=True):
        cells, value = [], Decimal(0)
        for d in documents:
            entry = scores[d.pk].get(team_id) or {
                "score": Decimal(0),
                "max_points": Decimal(0),
                "reviewed": False,
            }
            denominator = best[d.pk] if settings.normalize_to_best else entry["max_points"]
            percent = entry["score"] / denominator * HUNDRED if denominator else Decimal(0)
            cells.append(
                DocumentCell(entry["score"], entry["max_points"], percent, entry["reviewed"])
            )
            value += weights[d.pk] / HUNDRED * percent if weighted else entry["score"]
        teams[team_id] = TeamDocuments(cells, value, any(c.reviewed for c in cells))
    return DocumentsPart(
        documents=documents,
        mode=settings.documents_mode,
        normalize=settings.normalize_to_best,
        weights=weights,
        teams=teams,
        problems=weight_problems(league, documents) if weighted else [],
    )


def parsed_weights(documents, post):
    """``(weights by document pk, error)`` of the posted ``weight_<pk>`` fields: each 0 to 100
    and together 100. An error means none is to be saved."""
    weights = {}
    for document in documents:
        value = parse_amount(post.get(f"weight_{document.pk}") or "", high=HUNDRED)
        if value is None:
            return None, f"Give {document.name} a weight between 0 and 100%."
        weights[document.pk] = value
    if documents and (error := check_weights(sum(weights.values(), Decimal(0)))):
        return None, error
    return weights, None


def save_documents_settings(league, post) -> str | None:
    """Save the Documents tab's settings of ``league`` from ``post``: the mode, the switch
    "Normalize to the best team", the weights (weighted mode) and, for Soccer, the maximum the
    weighted part scales to (``max_documents``). Nothing is saved when anything is wrong; the
    return value is then the message, else ``None``."""
    documents = counting_documents(league)
    mode = post.get("mode") or WEIGHTED
    if mode not in RankingSettings.DocumentsMode.values:
        return "Choose Weighted or Sum of points."
    weights = {}
    if mode == WEIGHTED:
        weights, error = parsed_weights(documents, post)
        if error:
            return error
    maximum = None
    if "max_documents" in post:
        maximum = parse_amount(post.get("max_documents"), high=POINTS_LIMIT)
        if maximum is None or maximum <= 0:
            return f"The documents maximum must be a number above 0 and up to {POINTS_LIMIT:g}."
    settings = settings_of(league)
    settings.documents_mode = mode
    settings.normalize_to_best = post.get("normalize") == "on"
    if maximum is not None:
        settings.overall = {**settings.overall, "documents": str(maximum)}
    settings.save()
    for document in documents:
        if document.pk in weights and document.ranking_weight != weights[document.pk]:
            document.ranking_weight = weights[document.pk]
            document.save(update_fields=["ranking_weight"])
    return None
