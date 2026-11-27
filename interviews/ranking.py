"""What a league's interviews give each sport's Ranking page: a value from 0 to 100 per team."""

from decimal import Decimal

from documents.scoring import document_max_points
from interviews.models import Interview
from interviews.scoring import compute_interview_scores

HUNDRED = Decimal(100)


def counting_interviews(league) -> list[Interview]:
    """The league's interviews that feed the ranking: they count toward it and their rubric can
    give points."""
    return [
        interview
        for interview in Interview.objects.filter(league=league, counts_toward_ranking=True)
        if document_max_points(interview) > 0
    ]


def interview_counts(league) -> bool:
    """Whether any interview of the league feeds the ranking."""
    return bool(counting_interviews(league))


def interview_values(league) -> dict[int, Decimal]:
    """``{team_id: 0..100}``: each team's interview score as a share of the rubric maximum,
    averaged over all the league's counting interviews; a counting interview the team has no
    score in gives 0. Only teams with at least one counting score are included."""
    interviews = counting_interviews(league)
    totals: dict[int, Decimal] = {}
    for interview in interviews:
        for team_id, row in compute_interview_scores(interview).items():
            if row["scored"]:
                share = row["score"] / row["max_points"] * HUNDRED
                totals[team_id] = totals.get(team_id, Decimal(0)) + share
    return {
        team_id: (total / len(interviews)).quantize(Decimal("0.01"))
        for team_id, total in totals.items()
    }
