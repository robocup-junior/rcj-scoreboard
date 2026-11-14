"""The soccer award ranking (#402): a plain sum of the award criteria.

    total = gameplay points (Table 1) + each document that counts toward the ranking
            + the hand-entered interview, sportsmanship and community scores

A document adds its own score, times its weight in percent (``Document.ranking_weight``, unset
100): an absolute document its points, a normalized one its 0-1 score against the league's best
(shown as a percent). Ties go to the better gameplay place. Documents that are review-only are listed, not added.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from core.models import League, Stage, Team
from core.stage_summary import fixture_summaries
from documents.models import Document
from documents.scoring import compute_document_scores
from soccer.models import SOCCER_LEAGUE_APP, AwardScore
from soccer.ranking import stage_ranking

#: Table 1 of the published rubric: 30, 27 and 25 points for the first three places, then
#: ``28 - place``. Editable per tournament (``Tournament.award_scoring``).
DEFAULT_TOP_POINTS = (30, 27, 25)
DEFAULT_BASE = 28
#: The published maxima of the hand-entered criteria (2026 RCJ rubric: interview 5,
#: sportsmanship 3, community 5). Editable per tournament (``award_scoring["maxima"]``).
DEFAULT_MAXIMA = dict(AwardScore.MAXIMUM)


def scoring_for(tournament) -> dict:
    """The tournament's Table 1 conversion and disclosure, with the published defaults."""
    stored = tournament.award_scoring or {}
    top = stored.get("top_points")
    return {
        "top_points": [Decimal(str(p)) for p in (top if top else DEFAULT_TOP_POINTS)],
        "base": Decimal(str(stored.get("base", DEFAULT_BASE))),
        "disclosed": bool(stored.get("disclosed", False)),
        "maxima": maxima_for(tournament),
    }


def overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"total": Decimal, "reason": str}}``: totals an organizer set by hand."""
    out = {}
    for key, value in ((tournament.award_scoring or {}).get("overrides") or {}).items():
        try:
            out[int(key)] = {"total": Decimal(str(value["total"])), "reason": value["reason"]}
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def gameplay_overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"points": Decimal, "reason": str}}``: gameplay points set by hand."""
    out = {}
    for key, value in ((tournament.award_scoring or {}).get("gameplay_overrides") or {}).items():
        try:
            out[int(key)] = {"points": Decimal(str(value["points"])), "reason": value["reason"]}
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def maxima_for(tournament) -> dict[str, Decimal]:
    """``{criterion: maximum}`` of the interview, sportsmanship and community scores."""
    stored = (tournament.award_scoring or {}).get("maxima") or {}
    result = {}
    for criterion, default in DEFAULT_MAXIMA.items():
        try:
            value = Decimal(str(stored.get(criterion, default)))
        except InvalidOperation:
            value = Decimal(default)
        result[criterion] = value if value.is_finite() and value > 0 else Decimal(default)
    return result


def gameplay_points(place: int | None, scoring: dict) -> Decimal:
    """Table 1: the listed points for the first places, then ``max(0, base - place)``."""
    if place is None:
        return Decimal(0)
    top = scoring["top_points"]
    if place <= len(top):
        return top[place - 1]
    return max(Decimal(0), scoring["base"] - place)


def gameplay_places(league: League) -> dict[int, int]:
    """``{team_id: place}`` of the league's gameplay, from its last stage.

    The one seam to the league's final ranking (#373, shared places from #432): the final
    ranking of the last finished stage (``soccer.ranking.stage_ranking``). Teams without a
    place (nothing finished yet) are left out and score no gameplay points."""
    # Completion is derived from the results (no stored status): every round generated and
    # every non-bye match closed (``core.stage_summary``).
    candidates = list(
        Stage.objects.filter(league=league, league_app=SOCCER_LEAGUE_APP).order_by("-order")
    )
    summaries = fixture_summaries(candidates, with_changes=False)
    stages = [
        stage for stage in candidates if stage.pk in summaries and summaries[stage.pk].is_complete
    ][:1]
    if not stages:
        return {}
    stage = stages[0]
    return {row.team.pk: row.place for row in stage_ranking(stage) if row.place is not None}


@dataclass
class AwardRow:
    team: Team
    place: int | None
    gameplay: Decimal
    documents: dict = field(default_factory=dict)  # config pk -> Decimal
    #: ``(document, score)`` of the counted document columns, in column order.
    cells: list = field(default_factory=list)
    review_only: dict = field(default_factory=dict)  # config pk -> Decimal, not in the total
    unscored: dict = field(default_factory=dict)  # config pk -> reviewed (bool), no number
    hand_entered: dict = field(default_factory=dict)  # criterion -> Decimal
    total: Decimal = Decimal(0)
    rank: int = 0
    #: D-V4-14: the computed total, kept when an organizer overrode it by hand.
    computed_total: Decimal | None = None
    override_reason: str = ""
    #: The computed gameplay points, kept when an organizer overrode them by hand.
    computed_gameplay: Decimal | None = None
    gameplay_reason: str = ""

    @property
    def overridden(self) -> bool:
        return bool(self.override_reason)


@dataclass
class AwardRanking:
    rows: list[AwardRow]
    document_columns: list  # configs that count toward the ranking
    review_only_columns: list
    unscored_columns: list
    criteria: list[str]
    scoring: dict
    has_gameplay: bool


def _weight(config) -> Decimal:
    """The document's weight as a factor: 1 when no weight is set."""
    weight = config.ranking_weight
    return Decimal(1) if weight is None else weight / 100


def _shown(config, value) -> tuple[Decimal, bool]:
    """``(number, is_percent)`` as the sheet shows a document's score."""
    if config.score_mode == Document.ScoreMode.NORMALIZED:
        return value * 100, True
    return value, False


def award_ranking(league: League) -> AwardRanking:
    """The league's ranking: a fixed number of queries per league and document."""
    scoring = scoring_for(league.tournament)
    places = gameplay_places(league)
    configs = list(Document.objects.on().filter(league=league).order_by("order", "id"))
    unscored = [c for c in configs if c.is_unscored]
    counted = [c for c in configs if c.counts_toward_ranking and not c.is_unscored]
    review_only = [c for c in configs if not c.counts_toward_ranking and not c.is_unscored]
    scores = {c.pk: compute_document_scores(c) for c in configs}
    criteria = [c.value for c in AwardScore.Criterion]
    hand = {}
    for team_id, criterion, points in AwardScore.objects.filter(team__league=league).values_list(
        "team_id", "criterion", "points"
    ):
        hand.setdefault(team_id, {})[criterion] = points

    rows = []
    gameplay_over = gameplay_overrides_for(league.tournament)
    total_over = overrides_for(league.tournament)
    for team in league.teams.order_by("name"):
        place = places.get(team.pk)
        row = AwardRow(team=team, place=place, gameplay=gameplay_points(place, scoring))
        hand_gameplay = gameplay_over.get(team.pk)
        if hand_gameplay is not None:
            row.computed_gameplay = row.gameplay
            row.gameplay, row.gameplay_reason = hand_gameplay["points"], hand_gameplay["reason"]
        for config in counted:
            row.documents[config.pk] = scores[config.pk][team.pk]["score"]
        row.cells = [(config, *_shown(config, row.documents[config.pk])) for config in counted]
        for config in review_only:
            row.review_only[config.pk] = scores[config.pk][team.pk]["score"]
        for config in unscored:
            row.unscored[config.pk] = scores[config.pk][team.pk]["reviewed"]
        row.hand_entered = {c: Decimal(hand.get(team.pk, {}).get(c, 0)) for c in criteria}
        row.total = (
            row.gameplay
            + sum((row.documents[c.pk] * _weight(c) for c in counted), Decimal(0))
            + sum(row.hand_entered.values())
        )
        row.computed_total = row.total
        override = total_over.get(team.pk)
        if override is not None:
            row.total, row.override_reason = override["total"], override["reason"]
        rows.append(row)
    # Highest total first; a tie goes to the better gameplay place (no place: last).
    rows.sort(
        key=lambda r: (-r.total, r.place if r.place is not None else float("inf"), r.team.name)
    )
    rank, previous = 0, None
    for index, row in enumerate(rows, start=1):
        key = (row.total, row.place)
        if key != previous:
            rank, previous = index, key
        row.rank = rank
    return AwardRanking(rows, counted, review_only, unscored, criteria, scoring, bool(places))
