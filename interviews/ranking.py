"""What a league's interview gives each sport's Ranking page: a value from 0 to 100 per team."""

from decimal import Decimal

from documents.scoring import document_max_points
from interviews.models import Interview
from interviews.scoring import compute_interview_scores

HUNDRED = Decimal(100)


def interview_of(league) -> Interview | None:
    return Interview.objects.filter(league=league).first()


def interview_counts(league) -> bool:
    """Whether the league's interview feeds the ranking: it exists, counts toward the ranking
    and its rubric can give points."""
    interview = interview_of(league)
    return bool(
        interview and interview.counts_toward_ranking and document_max_points(interview) > 0
    )


def interview_values(league) -> dict[int, Decimal]:
    """``{team_id: 0..100}``: each team's interview score as a share of the rubric maximum, for
    the teams with at least one counting score only."""
    interview = interview_of(league)
    if interview is None:
        return {}
    return {
        team_id: (row["score"] / row["max_points"] * HUNDRED).quantize(Decimal("0.01"))
        for team_id, row in compute_interview_scores(interview).items()
        if row["scored"] and row["max_points"] > 0
    }
