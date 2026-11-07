"""The soccer award ranking (#402): a plain sum of the award criteria.

    total = gameplay points (Table 1)
            + the documents' part: the league's "documents are worth N points" times its
              weighted document score (``documents.scoring``, 0-100%)
            + the hand-entered interview, sportsmanship and community scores

No normalization (the 2026 RCJ "Award Criteria and Rubrics"). Ties go to the better gameplay
place. Documents that are review-only are listed, not added.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from core.models import League, Stage, Team
from core.stage_summary import fixture_summaries
from documents.models import Document
from documents.review import compute_material_scores
from documents.scoring import league_document_score
from soccer.models import SOCCER_LEAGUE_APP, AwardScore
from soccer.ranking import stage_ranking

#: Table 1 of the published rubric: 30, 27 and 25 points for the first three places, then
#: ``28 - place``. Editable per tournament (``Tournament.award_scoring``).
DEFAULT_TOP_POINTS = (30, 27, 25)
DEFAULT_BASE = 28
#: The published maxima of the hand-entered criteria (2026 RCJ rubric: interview 5,
#: sportsmanship 3, community 5). Editable per tournament (``award_scoring["maxima"]``).
DEFAULT_MAXIMA = dict(AwardScore.MAXIMUM)
#: What the documents are worth together: TDP 7, poster 5 and video 1 of the 2026 rubric.
DEFAULT_DOCUMENTS_POINTS = Decimal(13)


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


def documents_points_for(league: League) -> Decimal:
    """What the league's documents are worth in the award ranking: the league's setting
    (``award_scoring["documents_points"]``), else the published 13 (TDP 7, poster 5, video 1)."""
    stored = ((league.tournament.award_scoring or {}).get("documents_points") or {}).get(
        str(league.pk)
    )
    try:
        value = Decimal(str(stored)) if stored is not None else DEFAULT_DOCUMENTS_POINTS
    except InvalidOperation:
        return DEFAULT_DOCUMENTS_POINTS
    return value if value.is_finite() and value >= 0 else DEFAULT_DOCUMENTS_POINTS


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
    materials: dict = field(default_factory=dict)  # config pk -> Decimal
    review_only: dict = field(default_factory=dict)  # config pk -> Decimal, not in the total
    unscored: dict = field(default_factory=dict)  # config pk -> reviewed (bool), no number
    hand_entered: dict = field(default_factory=dict)  # criterion -> Decimal
    documents: Decimal = Decimal(0)  # the documents' part of the total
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
    material_columns: list  # configs that count toward the ranking
    review_only_columns: list
    unscored_columns: list
    criteria: list[str]
    scoring: dict
    has_gameplay: bool


def award_ranking(league: League) -> AwardRanking:
    """The league's ranking: a fixed number of queries per league and material."""
    scoring = scoring_for(league.tournament)
    places = gameplay_places(league)
    configs = list(
        Document.objects.filter(league=league, enabled=True)
        .exclude(requirement=Document.Requirement.OFF)
        .order_by("order", "id")
    )
    unscored = [c for c in configs if c.is_unscored]
    counted = [c for c in configs if c.counts_toward_ranking and not c.is_unscored]
    review_only = [c for c in configs if not c.counts_toward_ranking and not c.is_unscored]
    scores = {c.pk: compute_material_scores(c) for c in configs}
    league_scores = league_document_score(league, scores)
    documents_points = documents_points_for(league)
    criteria = [c.value for c in AwardScore.Criterion]
    hand = {}
    for team_id, criterion, points in AwardScore.objects.filter(team__league=league).values_list(
        "team_id", "criterion", "points"
    ):
        hand.setdefault(team_id, {})[criterion] = points

    rows = []
    gameplay_over = gameplay_overrides_for(league.tournament)
    for team in league.teams.order_by("name"):
        place = places.get(team.pk)
        row = AwardRow(team=team, place=place, gameplay=gameplay_points(place, scoring))
        hand_gameplay = gameplay_over.get(team.pk)
        if hand_gameplay is not None:
            row.computed_gameplay = row.gameplay
            row.gameplay, row.gameplay_reason = hand_gameplay["points"], hand_gameplay["reason"]
        for config in counted:
            row.materials[config.pk] = scores[config.pk][team.pk]["score"]
        for config in review_only:
            row.review_only[config.pk] = scores[config.pk][team.pk]["score"]
        for config in unscored:
            row.unscored[config.pk] = scores[config.pk][team.pk]["reviewed"]
        row.hand_entered = {c: Decimal(hand.get(team.pk, {}).get(c, 0)) for c in criteria}
        row.documents = (documents_points * league_scores[team.pk] / 100).quantize(Decimal("0.01"))
        row.total = row.gameplay + row.documents + sum(row.hand_entered.values())
        row.computed_total = row.total
        override = overrides_for(league.tournament).get(team.pk)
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
