"""The reviewer's to-do rows: states, who is left off, order and a fixed query count; and what
the organizers' to-do list asks about the same reviews."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import ReminderRule
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents import todo
from documents.review_todo import (
    neighbours,
    rows_for,
)
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    set_mentor,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


class Setup:
    """A league with one document of two rubric questions and a reviewer assigned to every team."""

    def __init__(self, name="Poster"):
        self.tournament = TournamentFactory(is_public=False)
        self.league = make_rescue_league(self.tournament)
        self.document = DocumentFactory(league=self.league, name=name)
        self.block = ReviewBlockFactory(document=self.document)
        self.questions = [ReviewQuestionFactory(review_block=self.block) for _ in range(2)]
        self.user = UserFactory()
        self.reviewer = ReviewerFactory(user=self.user, league=self.league)
        ReviewAssignmentFactory(review_block=self.block, reviewer=self.reviewer)

    def team(self, name, *, submitted=True, late=False):
        team = TeamFactory(league=self.league, name=name)
        kwargs = {"submitted_at": timezone.now(), "late": late} if submitted else {}
        submission = SubmissionFactory(team=team, document=self.document, **kwargs)
        return team, submission

    def review(self, submission, **fields):
        fields.setdefault("reviewed_version", submission.submitted_version())
        return ReviewFactory(submission=submission, reviewer=self.user, **fields)

    def rows(self):
        return rows_for(self.user, self.document)


s = module_world(Setup)


def _states(rows):
    return {row.team.name: row.state for row in rows}


def test_declared_conflict_is_not_listed(s):
    _, alpha = s.team("Alpha")
    s.team("Beta")
    s.review(alpha, conflict_declared_at=timezone.now())
    assert list(_states(s.rows())) == ["Beta"]


def test_uncovered_team_not_listed(s):
    alpha, _ = s.team("Alpha")
    beta, _ = s.team("Beta")
    other = ReviewerFactory(league=s.league)
    s.reviewer.block_assignments.all().delete()
    ReviewAssignmentFactory(review_block=s.block, reviewer=s.reviewer, team=alpha)
    ReviewAssignmentFactory(review_block=s.block, reviewer=other, team=beta)

    assert list(_states(s.rows())) == ["Alpha"]
    assert list(_states(rows_for(other.user, s.document))) == ["Beta"]


def test_neighbours_ends_are_none(s):
    for name in ("A", "B", "C"):
        s.team(name)
    rows = s.rows()
    pk = {r.team.name: r.team.pk for r in rows}

    first, last = neighbours(rows, pk["A"]), neighbours(rows, pk["C"])
    middle = neighbours(rows, pk["B"])

    assert first[0] is None and first[1].team.name == "B"
    assert last[0].team.name == "B" and last[1] is None
    assert (middle[0].team.name, middle[1].team.name) == ("A", "C")
    assert neighbours(rows, 0) == (None, None)


# --- The organizers' to-do list (``documents.todo``), from the Status page's rows --------------

REVIEW_STEPS = {"unreviewed_handin", "conflict_gap", "reopen_asked", "reviews_missing"}


def _context(s, days_before=30):
    ctx = TodoContext.load(s.tournament, staff=None)
    ctx.now = ctx.event_start - timedelta(days=days_before)
    return ctx


def _asked(s, days_before=30):
    """``{step: item}`` of the review to-dos of the league, that long before the first day."""
    items = league_todo(s.league, ctx=_context(s, days_before))
    return {item.step: item for item in items if item.step in REVIEW_STEPS and not item.hidden}


def test_the_organizers_are_asked_about_handins_nobody_can_review_and_about_reopening(s):
    code, at = s.league.abbrev, f"league:{s.league.pk}"
    alpha, _ = s.team("Alpha")
    beta, handin = s.team("Beta")
    s.team("Gamma", submitted=False)  # not handed in: nothing to review yet
    assert _asked(s) == {}  # every hand-in has its reviewer, and the first day is far

    # Only Alpha keeps the reviewer, who is a mentor of that team.
    s.reviewer.block_assignments.all().delete()
    assigned = ReviewAssignmentFactory(review_block=s.block, reviewer=s.reviewer, team=alpha)
    set_mentor(alpha, s.user.email)
    asked = _asked(s)
    assert set(asked) == {"unreviewed_handin", "conflict_gap"}
    alone, gap = asked["unreviewed_handin"], asked["conflict_gap"]
    assert alone.title == f"1 hand-in in {code} has no reviewer" and alone.required
    assert alone.covers == (f"{at}:unreviewed_handin:{s.document.pk}:{beta.pk}",)
    assert gap.title == f"1 hand-in in {code}: every reviewer has a conflict"
    assert gap.covers == (f"{at}:conflict_gap:{s.document.pk}:{alpha.pk}",)
    assigned.conflict_confirmed = True  # an organizer lets the mentor review after all
    assigned.save()
    assert set(_asked(s)) == {"unreviewed_handin"}

    ReviewAssignmentFactory(review_block=s.block, reviewer=s.reviewer, team=beta)
    review = s.review(handin, submitted_at=timezone.now(), reopen_requested_at=timezone.now())
    [reopen] = _asked(s).values()
    assert reopen.title == f"1 reviewer asks to change a submitted review in {code}"
    assert (reopen.required, reopen.due) == (False, None)
    assert reopen.since == review.reopen_requested_at  # hosts may set how long after it
    # Dismissing says no to this request; the next one, of a later submission, is asked again.
    assert reopen.covers == (
        f"{at}:reopen_asked:{s.document.pk}:{beta.pk}:{s.user.pk}"
        f":{int(review.submitted_at.timestamp())}",
    )


def test_missing_reviews_are_asked_for_from_the_set_time_before_the_first_day(s):
    s.team("Alpha")
    _, beta = s.team("Beta")
    s.team("Gamma", submitted=False)
    other = ReviewerFactory(league=s.league)
    ReviewAssignmentFactory(review_block=s.block, reviewer=other)
    s.review(beta, submitted_at=timezone.now())
    assert _asked(s, days_before=8) == {}
    [missing] = _asked(s, days_before=6).values()
    # Each assigned reviewer counts: two for Alpha, the other reviewer for Beta.
    assert missing.title == f"3 reviews in {s.league.abbrev} are still missing"
    assert (missing.step, missing.required) == ("reviews_missing", False)

    rule = ReminderRule.objects.create(
        tournament=s.tournament, category="todo.reviews_missing", reminders=[{"before": 14400}]
    )
    assert list(_asked(s, days_before=8)) == ["reviews_missing"]  # ten days now
    rule.delete()
    ReminderRule.objects.create(tournament=s.tournament, category="todo.reviews_missing")  # off
    assert _asked(s, days_before=1) == {}


def test_the_review_to_dos_cost_the_same_queries_whatever_the_teams_and_reviewers(s):
    def queries():
        ctx = _context(s, days_before=1)
        assert ctx.rules  # the settings are the engine's one query, not ours
        data = ctx.data["documents"]
        data[s.league.pk].rows.clear()
        with CaptureQueriesContext(connection) as loading:
            todo._load_rows(ctx, data)
        with CaptureQueriesContext(connection) as building:
            assert todo.items(s.league, ctx)
        assert len(building) == 0
        return len(loading), [q["sql"].split(" FROM ")[1][:40] for q in loading]

    s.team("Alpha")
    s.team("Beta")
    few, sql = queries()
    for name in ("Gamma", "Delta", "Epsilon"):
        s.team(name)
    assert queries()[0] == few
    # The conflicts of all reviewers are read at once (``conflict_reasons_many``).
    ReviewAssignmentFactory(review_block=s.block, reviewer=ReviewerFactory(league=s.league))
    more, sql = queries()
    assert more == few, sql
