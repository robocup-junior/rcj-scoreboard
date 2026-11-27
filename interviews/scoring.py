"""Interview scores: what the interviewers' scores give each team.

Per rubric question the counting scores are averaged (``documents.scoring.question_average``,
trimmed from five interviewers on) and capped at the question's top; the sum is capped at the
rubric maximum (``documents.scoring.document_max_points``). There is no penalty.
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Exists, OuterRef

from documents.scoring import document_max_points, question_top
from documents.submissions import document_points
from interviews.models import InterviewAssignment, InterviewQuestion, InterviewScore


def counting_scores_qs(interview):
    """The scores of ``interview`` that count: submitted, no declared conflict, and the
    interviewer is still assigned to the team."""
    assigned = InterviewAssignment.objects.filter(
        interview=interview, team=OuterRef("team"), interviewer=OuterRef("interviewer")
    )
    return InterviewScore.objects.filter(
        Exists(assigned),
        interview=interview,
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
    )


def compute_interview_scores(interview) -> dict:
    """``{team_id: {"score": Decimal, "scored": bool, "max_points": Decimal}}`` for every team
    of the interview's league; ``scored`` when the team has a counting score."""
    tops = {
        str(q.pk): question_top(q)
        for q in InterviewQuestion.objects.filter(review_block__interview=interview)
    }
    max_points = document_max_points(interview)
    by_team = defaultdict(list)
    for score in counting_scores_qs(interview):
        by_team[score.team_id].append(score.scores)

    result = {}
    for team in interview.league.teams.all():
        score_maps = by_team.get(team.id, [])
        result[team.id] = {
            "score": min(document_points(score_maps, tops), max_points).quantize(Decimal("0.01")),
            "scored": bool(score_maps),
            "max_points": max_points,
        }
    return result
