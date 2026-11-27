"""The soccer Overall ranking (#402): the award total, in points.

    total = gameplay points (Table 1) + the documents part
            + the interview, sportsmanship and community scores

The documents part is set per league on the Ranking page's Documents tab (``documents.ranking``):
*weighted* scales the weighted percent to the league's documents maximum, *sum of points* adds the
counting documents' rubric points. The interview is computed from the league's interview
(``interviews.ranking``: 0 to 100, scaled to the interview maximum) when it counts toward the
ranking; a score entered by hand overrides it. Sportsmanship and community are entered by hand.
Ties go to the better gameplay place. Documents that are review-only are listed, not added. A team
with no gameplay place, no scored document or no interview score is incomplete (it counts 0 for
that part).
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from core.models import League, Stage, Team
from core.stage_summary import fixture_summaries
from documents.models import Document
from documents.ranking import documents_part, settings_of
from documents.scoring import compute_document_scores, counting_documents
from interviews.ranking import interview_counts, interview_values
from soccer.models import SOCCER_LEAGUE_APP, AwardScore
from soccer.results.stage_ranking import stage_ranking

#: Table 1 of the published rubric: 30, 27 and 25 points for the first three places, then
#: ``28 - place``. Editable per tournament (``Tournament.award_scoring``).
DEFAULT_TOP_POINTS = (30, 27, 25)
DEFAULT_BASE = 28
#: The published maxima of the hand-entered criteria (2026 RCJ rubric: interview 5,
#: sportsmanship 3, community 5) and the most the documents give. Editable per league on the
#: Ranking page (``RankingSettings.overall``).
DEFAULT_MAXIMA = {**AwardScore.MAXIMUM, "documents": 13}


def scoring_for(tournament) -> dict:
    """The tournament's Table 1 conversion, with the published defaults."""
    stored = tournament.award_scoring or {}
    top = stored.get("top_points")
    return {
        "top_points": [Decimal(str(p)) for p in (top if top else DEFAULT_TOP_POINTS)],
        "base": Decimal(str(stored.get("base", DEFAULT_BASE))),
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


def maxima_for(league) -> dict[str, Decimal]:
    """``{part: maximum}`` of the league's documents and its interview, sportsmanship and
    community scores."""
    stored = settings_of(league).overall or {}
    result = {}
    for part, default in DEFAULT_MAXIMA.items():
        try:
            value = Decimal(str(stored.get(part, default)))
        except InvalidOperation:
            value = Decimal(default)
        result[part] = value if value.is_finite() and value > 0 else Decimal(default)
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
    ranking of the last finished stage (``soccer.results.stage_ranking.stage_ranking``). Teams without a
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
    documents: dict = field(default_factory=dict)  # config pk -> Decimal points
    #: What the documents part adds to the total, in points.
    document_points: Decimal = Decimal(0)
    review_only: dict = field(default_factory=dict)  # config pk -> Decimal, not in the total
    unscored: dict = field(default_factory=dict)  # config pk -> reviewed (bool), no number
    hand_entered: dict = field(default_factory=dict)  # criterion -> Decimal (0 when not entered)
    hand_saved: dict = field(default_factory=dict)  # criterion -> Decimal, None when not entered
    total: Decimal = Decimal(0)
    rank: int | None = None
    #: What is missing ("no gameplay place", "no scored document", "no interview score"): that
    #: part counts 0.
    incomplete: list = field(default_factory=list)
    #: D-V4-14: the computed total, kept when an organizer overrode it by hand.
    computed_total: Decimal | None = None
    override_reason: str = ""
    #: The computed gameplay points, kept when an organizer overrode them by hand.
    computed_gameplay: Decimal | None = None
    gameplay_reason: str = ""
    #: The interview points computed from the interviewers' scores (``None``: none, or the
    #: league's interview does not count); a hand-entered interview score overrides them.
    computed_interview: Decimal | None = None
    interview_overridden: bool = False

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
    maxima: dict
    documents_weighted: bool
    has_gameplay: bool
    #: The league's interview counts toward the ranking: its points are computed.
    interview_computed: bool = False


def award_ranking(league: League) -> AwardRanking:
    """The league's ranking: a fixed number of queries per league and document."""
    scoring = scoring_for(league.tournament)
    maxima = maxima_for(league)
    settings = settings_of(league)
    places = gameplay_places(league)
    configs = list(Document.objects.on().filter(league=league).order_by("order", "id"))
    unscored = [c for c in configs if c.is_unscored]
    counted = counting_documents(league, configs)
    review_only = [c for c in configs if not c.counts_toward_ranking and not c.is_unscored]
    part = documents_part(league, settings, counted)
    scores = {c.pk: compute_document_scores(c) for c in review_only + unscored}
    criteria = [c.value for c in AwardScore.Criterion]
    hand = {}
    for team_id, criterion, points in AwardScore.objects.filter(team__league=league).values_list(
        "team_id", "criterion", "points"
    ):
        hand.setdefault(team_id, {})[criterion] = points
    interview_computed = interview_counts(league)
    interviews = interview_values(league) if interview_computed else {}
    interview_key = AwardScore.Criterion.INTERVIEW.value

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
        team_documents = part.teams[team.pk]
        for config, cell in zip(counted, team_documents.cells, strict=True):
            row.documents[config.pk] = cell.points
        row.document_points = (
            team_documents.value / 100 * maxima["documents"]
            if part.weighted
            else team_documents.value
        )
        for config in review_only:
            row.review_only[config.pk] = scores[config.pk][team.pk]["score"]
        for config in unscored:
            row.unscored[config.pk] = scores[config.pk][team.pk]["reviewed"]
        row.hand_entered = {c: Decimal(hand.get(team.pk, {}).get(c, 0)) for c in criteria}
        row.hand_saved = {c: hand.get(team.pk, {}).get(c) for c in criteria}
        if interview_computed:
            value = interviews.get(team.pk)
            if value is not None:
                row.computed_interview = (value / 100 * maxima[interview_key]).quantize(
                    Decimal("0.01")
                )
            row.interview_overridden = row.hand_saved[interview_key] is not None
            if not row.interview_overridden:
                row.hand_entered[interview_key] = row.computed_interview or Decimal(0)
        if place is None:
            row.incomplete.append("no gameplay place")
        if counted and not team_documents.scored:
            row.incomplete.append("no scored document")
        if interview_computed and row.computed_interview is None and not row.interview_overridden:
            row.incomplete.append("no interview score")
        row.total = row.gameplay + row.document_points + sum(row.hand_entered.values())
        row.computed_total = row.total
        override = total_over.get(team.pk)
        if override is not None:
            row.total, row.override_reason = override["total"], override["reason"]
        rows.append(row)

    # Highest total first; a tie goes to the better gameplay place (no place: last). A team that
    # is incomplete or has a total of 0 gets no rank (``None``) and is listed after the ranked.
    def ranked(row):
        return not row.incomplete and row.total > 0

    rows.sort(
        key=lambda r: (
            not ranked(r),
            -r.total,
            (r.place if r.place is not None else float("inf")) if ranked(r) else 0,
            r.team.name,
        )
    )
    rank, previous = 0, None
    for index, row in enumerate(rows, start=1):
        if not ranked(row):
            row.rank = None
            continue
        key = (row.total, row.place)
        if key != previous:
            rank, previous = index, key
        row.rank = rank
    return AwardRanking(
        rows,
        counted,
        review_only,
        unscored,
        criteria,
        scoring,
        maxima,
        part.weighted,
        bool(places),
        interview_computed,
    )
