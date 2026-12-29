"""Where the scoring of an interview stands: each interviewer's state and total per team, for
the Status tab, the team page and the progress on the Interviews tab."""

from decimal import Decimal

from django.db.models import Count, Exists, OuterRef
from django.utils.translation import gettext_lazy as _

from documents.scoring import is_scored, question_top
from interviews.models import InterviewAssignment, InterviewScore


def counting_scores_qs(*interviews):
    """Submitted, non-conflicted scores of ``interviews`` whose interviewer is still assigned."""
    assigned = InterviewAssignment.objects.filter(
        interview=OuterRef("interview"),
        team=OuterRef("team"),
        interviewer=OuterRef("interviewer"),
    )
    return InterviewScore.objects.filter(
        Exists(assigned),
        interview__in=interviews,
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
    )


STATES = {
    "not_started": _("Not started"),
    "in_progress": _("In progress"),
    "submitted": _("Submitted"),
    "conflict": _("Conflict declared"),
}
#: The pill class of each state.
PILLS = {"not_started": "mute", "in_progress": "warn", "submitted": "ok", "conflict": "danger"}


def state_of(score) -> str:
    if score is None:
        return "not_started"
    if score.conflict_declared_at:
        return "conflict"
    if score.submitted_at:
        return "submitted"
    has_work = any(is_scored(v) for v in (score.scores or {}).values()) or any(
        (c or "").strip() for c in (score.comments or {}).values()
    )
    return "in_progress" if has_work else "not_started"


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


def counting_scores_by_interview(interviews) -> dict[int, int]:
    """Batched count of submitted, non-conflicted, still-assigned scores per interview."""
    ids = [i.pk for i in interviews]
    if not ids:
        return {}
    assigned = InterviewAssignment.objects.filter(
        interview=OuterRef("interview"),
        team=OuterRef("team"),
        interviewer=OuterRef("interviewer"),
    )
    return dict(
        InterviewScore.objects.filter(
            Exists(assigned),
            interview_id__in=ids,
            submitted_at__isnull=False,
            conflict_declared_at__isnull=True,
        )
        .values_list("interview_id")
        .annotate(n=Count("pk"))
        .order_by()
    )


def progress(interview) -> tuple[int, int]:
    """``(counting scores, expected scores)``: expected is teams x interviewers per team."""
    teams = interview.league.teams.count()
    return counting_scores_qs(interview).count(), teams * interview.interviewers_per_team


def team_rows(interview, *, evaluation=None) -> list[dict]:
    """A row per team of the league: its assigned interviewers with state and total, and the
    team's result (``scores_for_interview``)."""
    blocks = blocks_of(interview)
    scores = {
        (s.team_id, s.interviewer_id): s for s in InterviewScore.objects.filter(interview=interview)
    }
    assigned: dict[int, list] = {}
    for row in InterviewAssignment.objects.filter(interview=interview).select_related(
        "interviewer"
    ):
        assigned.setdefault(row.team_id, []).append(row.interviewer)
    from documents.graphs.rubric import scores_for_interview

    results = scores_for_interview(interview, evaluation=evaluation)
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
                "short": len(entries) < interview.interviewers_per_team,
                "result": results[team.pk],
            }
        )
    return rows
