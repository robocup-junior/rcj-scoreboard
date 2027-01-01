"""The interviewer's to-do list ("My interviews"): one row per team assigned to them, with their
own progress on its score. Pure reads, a fixed number of queries per interview.

State of a row (``documents.review_todo``'s names): ``submitted``, ``in_progress`` (a score or a
comment), else ``not_started``. Teams left off: declared as a conflict by the interviewer, or
conflicted (``documents.conflicts``) unless an organizer confirmed the assignment."""

from dataclasses import dataclass
from decimal import Decimal

from django.urls import reverse

from core.roles import Cap
from documents.conflicts import conflict_reasons
from documents.review_todo import IN_PROGRESS, NOT_STARTED, SUBMITTED, next_unfinished
from documents.scoring import document_max_points, is_scored, question_top
from inspection.nav import sports_holding
from interviews.models import Interview, InterviewAssignment, InterviewQuestion, InterviewScore


@dataclass
class InterviewRow:
    team: object
    score: InterviewScore | None
    state: str
    scored: int
    total: int
    points: Decimal
    url: str


@dataclass
class InterviewCard:
    interview: Interview
    rows: list[InterviewRow]
    done: int
    max_points: Decimal

    @property
    def next_row(self) -> InterviewRow | None:
        return next_unfinished(self.rows)


def score_url(interview, team, page="score") -> str:
    kwargs = {"slug": interview.league.tournament.slug, "pk": interview.pk, "team_pk": team.pk}
    return reverse(f"interviews:{page}", kwargs=kwargs)


def score_state(score, scored) -> str:
    if score is None:
        return NOT_STARTED
    if score.submitted_at:
        return SUBMITTED
    if scored or any(str(text).strip() for text in score.comments.values()):
        return IN_PROGRESS
    return NOT_STARTED


def left_out(assignment, score, reasons) -> bool:
    """Whether the interviewer of ``assignment`` does not score its team: they declared a
    conflict on their ``score`` (None: no score yet), or one was found (``reasons``, the team's
    entry of ``documents.conflicts.conflict_reasons``) and no organizer confirmed the
    assignment."""
    if score is not None and score.conflict_declared_at:
        return True
    return bool(reasons) and not assignment.conflict_confirmed


def _card(user, interview) -> InterviewCard:
    questions = list(InterviewQuestion.objects.filter(review_block__interview=interview))
    max_points = document_max_points(interview)
    assignments = list(
        InterviewAssignment.objects.filter(interview=interview, interviewer=user)
        .select_related("team")
        .order_by("team__name", "team_id")
    )
    teams = [a.team for a in assignments]
    conflicted = conflict_reasons(user, interview.league, teams)
    scores = {
        s.team_id: s for s in InterviewScore.objects.filter(interview=interview, interviewer=user)
    }
    rows = []
    for assignment in assignments:
        team = assignment.team
        score = scores.get(team.pk)
        if left_out(assignment, score, conflicted.get(team.pk)):
            continue
        mine = score.scores if score else {}
        given = [
            min(Decimal(str(mine[str(q.pk)])), question_top(q))
            for q in questions
            if is_scored(mine.get(str(q.pk)))
        ]
        rows.append(
            InterviewRow(
                team=team,
                score=score,
                state=score_state(score, len(given)),
                scored=len(given),
                total=len(questions),
                points=sum(given, Decimal(0)),
                url=score_url(interview, team),
            )
        )
    done = sum(1 for row in rows if row.state == SUBMITTED)
    return InterviewCard(interview=interview, rows=rows, done=done, max_points=max_points)


def interview_sports(staff) -> list[str]:
    """The sports in which the caller (a ``core.scopes`` staff snapshot) scores interviews."""
    return sports_holding(staff, (Cap.INTERVIEW_SCORE,))


def interview_cards(user, tournament, sports) -> list[InterviewCard]:
    """A card per interview of ``sports``' leagues in ``tournament`` with a team assigned to
    ``user``, in league order."""
    interviews = (
        Interview.objects.filter(
            league__tournament=tournament,
            league__league_type__in=sports,
            assignments__interviewer=user,
        )
        .distinct()
        .select_related("league", "league__tournament")
        .order_by("league__order", "league__name")
    )
    return [_card(user, interview) for interview in interviews]


def rows_for(user, interview) -> list[InterviewRow]:
    """The rows of one interview, by the same rules as ``interview_cards``."""
    return _card(user, interview).rows


def todo_count(user, tournament, sports=None) -> int:
    """The teams ``user`` still has to score in ``tournament``. ``sports``: the caller's
    ``interview_sports``, when it has them."""
    from core.scopes import staff_snapshot

    if sports is None:
        sports = interview_sports(staff_snapshot(user, tournament))
    return sum(
        1
        for card in interview_cards(user, tournament, sports)
        for row in card.rows
        if row.state != SUBMITTED
    )
