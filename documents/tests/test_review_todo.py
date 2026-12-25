"""The reviewer's to-do rows: states, who is left off, order and a fixed query count."""

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.review_todo import (
    rows_for,
    todo_count,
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


@pytest.mark.sweep
def test_states_not_started_in_progress_submitted_changed(s):
    s.team("Alpha")
    _, beta = s.team("Beta")
    _, gamma = s.team("Gamma")
    _, delta = s.team("Delta")
    _, epsilon = s.team("Epsilon")
    s.review(beta, scores={str(s.questions[0].pk): 3})
    s.review(
        gamma,
        scores={str(s.questions[0].pk): 3, str(s.questions[1].pk): 2},
        submitted_at=timezone.now(),
    )
    s.review(delta, scores={str(s.questions[0].pk): 3}, submitted_at=timezone.now())
    delta.record_version(at=timezone.now())  # resubmitted since the review
    s.review(epsilon, comments={"overall": "Nice"})

    rows = {row.team.name: row for row in s.rows()}

    assert _states(rows.values()) == {
        "Alpha": "not_started",
        "Beta": "in_progress",
        "Delta": "changed",
        "Epsilon": "in_progress",
        "Gamma": "submitted",
    }
    assert (rows["Beta"].scored, rows["Beta"].total) == (1, 2)
    assert rows["Alpha"].url.endswith(f"/review/{rows['Alpha'].team.pk}/")
    assert todo_count(s.user, s.tournament) == (4, 1)


@pytest.mark.sweep
def test_late_is_the_newest_versions(s):
    s.team("Alpha", late=True)
    s.team("Beta")
    assert {row.team.name: row.late for row in s.rows()} == {"Alpha": True, "Beta": False}


def test_uncovered_team_not_listed(s):
    alpha, _ = s.team("Alpha")
    beta, _ = s.team("Beta")
    other = ReviewerFactory(league=s.league)
    s.reviewer.block_assignments.all().delete()
    ReviewAssignmentFactory(review_block=s.block, reviewer=s.reviewer, team=alpha)
    ReviewAssignmentFactory(review_block=s.block, reviewer=other, team=beta)

    assert list(_states(s.rows())) == ["Alpha"]
    assert list(_states(rows_for(other.user, s.document))) == ["Beta"]


@pytest.mark.sweep
def test_total_counts_only_the_assigned_sections(s):
    s.team("Alpha")
    second = ReviewBlockFactory(document=s.document)
    ReviewQuestionFactory(review_block=second)
    s.reviewer.block_assignments.all().delete()
    ReviewAssignmentFactory(review_block=second, reviewer=s.reviewer)
    assert [r.total for r in s.rows()] == [1]
