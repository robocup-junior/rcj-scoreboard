"""Where the scoring of an interview stands: each interviewer's state and total per team, for
the Status tab, the team page and the progress on the Interviews tab."""

from collections import Counter
from decimal import Decimal

from documents.graphs.rubric import scores_for_interview
from documents.scoring import is_scored, question_top
from interviews.models import InterviewScore
from interviews.scoring import assignments_qs, counting_scores_qs

STATES = {
    "not_started": "Not started",
    "in_progress": "In progress",
    "submitted": "Submitted",
    "conflict": "Conflict declared",
}
#: The pill class of each state.
PILLS = {"not_started": "mute", "in_progress": "warn", "submitted": "ok", "conflict": "danger"}


def state_of(score) -> str:
    if score is None:
        return "not_started"
    if score.conflict_declared_at:
        return "conflict"
    return "submitted" if score.submitted_at else "in_progress"


def blocks_of(interview) -> list:
    """The rubric blocks with their questions, in order."""
    return list(interview.review_blocks.prefetch_related("questions"))


def total_of(score, blocks) -> Decimal | None:
    """One interviewer's points: each scored question, capped at its top. None before any."""
    if score is None:
        return None
    values = [
        min(Decimal(str(score.scores[str(q.pk)])), question_top(q))
        for block in blocks
        for q in block.questions.all()
        if is_scored(score.scores.get(str(q.pk)))
    ]
    return sum(values, Decimal(0)) if values else None


def progress(interview) -> tuple[int, int]:
    """``(counting scores, expected scores)``: expected is teams x interviewers per team."""
    teams = interview.league.teams.count()
    return counting_scores_qs(interview).count(), teams * interview.interviewers_per_team


def team_rows(interview) -> list[dict]:
    """A row per team of the league: its assigned interviewers with state and total, and the
    team's result (``scores_for_interview``)."""
    blocks = blocks_of(interview)
    scores = {
        (s.team_id, s.interviewer_id): s for s in InterviewScore.objects.filter(interview=interview)
    }
    assigned: dict[int, list] = {}
    counting: Counter = Counter()  # team pk -> interviewers without a declared conflict
    for row in assignments_qs([interview]).select_related("interviewer"):
        assigned.setdefault(row.team_id, []).append(row.interviewer)
        counting[row.team_id] += not row.conflict_declared
    results = scores_for_interview(interview)
    rows = []
    for team in interview.league.teams.order_by("name"):
        entries = []
        for user in sorted(
            assigned.get(team.pk, []), key=lambda u: (u.get_full_name() or u.email).lower()
        ):
            score = scores.get((team.pk, user.pk))
            state = state_of(score)
            entries.append(
                {
                    "interviewer": user,
                    "state": state,
                    "label": STATES[state],
                    "pill": PILLS[state],
                    "total": total_of(score, blocks),
                }
            )
        rows.append(
            {
                "team": team,
                "entries": entries,
                "short": counting[team.pk] < interview.interviewers_per_team,
                "result": results[team.pk],
            }
        )
    return rows
