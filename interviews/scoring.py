"""Interview scores: what the interviewers' scores give each team.

Per rubric question the counting scores are averaged (``documents.scoring.question_average``,
trimmed from five interviewers on) and capped at the question's top; the sum is capped at the
rubric maximum. There is no penalty.
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Exists, OuterRef

from documents.scoring import is_scored, question_average, question_top
from interviews.models import InterviewAssignment, InterviewScore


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


def _questions(interview) -> list:
    blocks = interview.review_blocks.prefetch_related("questions")
    return [question for block in blocks for question in block.questions.all()]


def interview_max_points(interview) -> Decimal:
    """The most the interview can give: the sum of its rubric questions' tops (0 with none)."""
    return sum((question_top(q) for q in _questions(interview)), Decimal(0))


def compute_interview_scores(interview) -> dict:
    """``{team_id: {"score": Decimal, "scored": bool, "max_points": Decimal}}`` for every team
    of the interview's league; ``scored`` when the team has a counting score."""
    questions = _questions(interview)
    max_points = sum((question_top(q) for q in questions), Decimal(0))
    by_team = defaultdict(list)
    for score in counting_scores_qs(interview):
        by_team[score.team_id].append(score.scores)

    def earned(score_maps):
        total = Decimal(0)
        for question in questions:
            key = str(question.id)
            ratings = [Decimal(str(s[key])) for s in score_maps if is_scored(s.get(key))]
            total += min(question_average(ratings), question_top(question))
        return total

    result = {}
    for team in interview.league.teams.all():
        score_maps = by_team.get(team.id, [])
        result[team.id] = {
            "score": min(earned(score_maps), max_points).quantize(Decimal("0.01")),
            "scored": bool(score_maps),
            "max_points": max_points,
        }
    return result
