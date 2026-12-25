"""Where the scoring of an interview stands: each interviewer's state and total per team, for
the Status tab, the team page and the progress on the Interviews tab."""

from collections import Counter

from documents.graphs.rubric import scores_for_interview
from documents.models.judging import CONFLICT_DECLARED, IN_PROGRESS, NOT_STARTED, SUBMITTED
from documents.scoring import points_given, rubric_questions
from interviews.models import InterviewScore
from interviews.scoring import assignments_qs, counting_scores_qs

#: The label and the pill class of each state (``JudgeSheet.state``).
STATES = {
    NOT_STARTED: ("Not started", "mute"),
    IN_PROGRESS: ("In progress", "warn"),
    SUBMITTED: ("Submitted", "ok"),
    CONFLICT_DECLARED: ("Conflict declared", "danger"),
}


def score_entry(interviewer, score, questions) -> dict:
    """How far ``interviewer`` is with ``score`` (None: not begun) of the rubric ``questions``;
    ``total``: the points given so far, None before any."""
    given = points_given(score or InterviewScore(), questions)
    state = (score or InterviewScore()).state(len(given))
    label, pill = STATES[state]
    return {
        "interviewer": interviewer,
        "state": state,
        "label": label,
        "pill": pill,
        "total": sum(given) if given else None,
    }


def progress(interview) -> tuple[int, int]:
    """``(counting scores, expected scores)``: expected is teams x interviewers per team."""
    teams = interview.league.teams.count()
    return counting_scores_qs(interview).count(), teams * interview.interviewers_per_team


def team_rows(interview) -> list[dict]:
    """A row per team of the league: its assigned interviewers with state and total, and the
    team's result (``scores_for_interview``)."""
    questions = rubric_questions(interview)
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
        users = sorted(
            assigned.get(team.pk, []), key=lambda u: (u.get_full_name() or u.email).lower()
        )
        rows.append(
            {
                "team": team,
                "entries": [
                    score_entry(user, scores.get((team.pk, user.pk)), questions) for user in users
                ],
                "short": counting[team.pk] < interview.interviewers_per_team,
                "result": results[team.pk],
            }
        )
    return rows
