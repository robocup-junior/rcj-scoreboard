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
    averaged over the league's counting interviews it has a score in."""
    shares: dict[int, list[Decimal]] = {}
    for interview in counting_interviews(league):
        for team_id, row in compute_interview_scores(interview).items():
            if row["scored"] and row["max_points"] > 0:
                shares.setdefault(team_id, []).append(row["score"] / row["max_points"] * HUNDRED)
    return {
        team_id: (sum(values, Decimal(0)) / len(values)).quantize(Decimal("0.01"))
        for team_id, values in shares.items()
    }
