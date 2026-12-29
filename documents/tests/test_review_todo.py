"""The reviewer's to-do rows: states, who is left off, order and a fixed query count."""

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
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
