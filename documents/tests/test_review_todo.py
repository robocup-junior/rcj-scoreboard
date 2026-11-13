"""The reviewer's to-do rows: states, who is left off, order and a fixed query count."""

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.models import Reviewer
from documents.review_todo import (
    neighbours,
    next_unfinished,
    review_cards,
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
    team_contact,
)

pytestmark = pytest.mark.django_db


class Setup:
    """A league with one document of two rubric questions and a reviewer assigned to every team."""

    def __init__(self, name="Poster"):
        self.tournament = TournamentFactory(is_public=False)
        self.league = make_rescue_league(self.tournament)
        self.document = DocumentFactory(league=self.league, name=name)
        self.block = ReviewBlockFactory(league=self.league, document=self.document)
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


def _states(rows):
    return {row.team.name: row.state for row in rows}


def test_states_not_started_in_progress_submitted_changed():
    s = Setup()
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


def test_late_is_the_newest_versions():
    s = Setup()
    s.team("Alpha", late=True)
    s.team("Beta")
    assert {row.team.name: row.late for row in s.rows()} == {"Alpha": True, "Beta": False}


def test_draft_only_team_is_not_listed():
    s = Setup()
    s.team("Alpha")
    s.team("Drafty", submitted=False)
    assert list(_states(s.rows())) == ["Alpha"]


def test_conflicted_team_not_listed_unless_host_confirmed():
    s = Setup()
    alpha, _ = s.team("Alpha")
    beta, _ = s.team("Beta")
    contact = team_contact(alpha)
    reviewer = ReviewerFactory(user=contact, league=s.league)
    ReviewAssignmentFactory(review_block=s.block, reviewer=reviewer, team=beta)
    assert [r.team.name for r in rows_for(contact, s.document)] == ["Beta"]

    # A host confirming the reviewer for their own team lifts that conflict.
    ReviewAssignmentFactory(
        review_block=s.block, reviewer=reviewer, team=alpha, conflict_confirmed=True
    )
    assert [r.team.name for r in rows_for(contact, s.document)] == ["Alpha", "Beta"]


def test_declared_conflict_is_not_listed():
    s = Setup()
    _, alpha = s.team("Alpha")
    s.team("Beta")
    s.review(alpha, conflict_declared_at=timezone.now())
    assert list(_states(s.rows())) == ["Beta"]


def test_uncovered_team_not_listed():
    s = Setup()
    alpha, _ = s.team("Alpha")
    beta, _ = s.team("Beta")
    other = ReviewerFactory(league=s.league)
    s.reviewer.block_assignments.all().delete()
    ReviewAssignmentFactory(review_block=s.block, reviewer=s.reviewer, team=alpha)
    ReviewAssignmentFactory(review_block=s.block, reviewer=other, team=beta)

    assert list(_states(s.rows())) == ["Alpha"]
    assert list(_states(rows_for(other.user, s.document))) == ["Beta"]


def test_total_counts_only_the_assigned_sections():
    s = Setup()
    s.team("Alpha")
    second = ReviewBlockFactory(league=s.league, document=s.document)
    ReviewQuestionFactory(review_block=second)
    s.reviewer.block_assignments.all().delete()
    ReviewAssignmentFactory(review_block=second, reviewer=s.reviewer)
    assert [r.total for r in s.rows()] == [1]


def test_rows_order_by_league_document_team():
    s = Setup("Poster")
    other_league = make_rescue_league(s.tournament, abbrev="RM", order=s.league.order + 10)
    other_row = ReviewerFactory(user=s.user, league=other_league)
    s.team("Zed")
    s.team("Amy")
    zeta = DocumentFactory(league=s.league, name="Zeta", order=9)
    block = ReviewBlockFactory(league=s.league, document=zeta)
    ReviewQuestionFactory(review_block=block)
    ReviewAssignmentFactory(review_block=block, reviewer=s.reviewer)
    SubmissionFactory(
        team=TeamFactory(league=s.league, name="Mia"), document=zeta, submitted_at=timezone.now()
    )
    maze = DocumentFactory(league=other_league, name="Maze doc")
    maze_block = ReviewBlockFactory(league=other_league, document=maze)
    ReviewQuestionFactory(review_block=maze_block)
    ReviewAssignmentFactory(review_block=maze_block, reviewer=other_row)
    SubmissionFactory(
        team=TeamFactory(league=other_league, name="Bob"),
        document=maze,
        submitted_at=timezone.now(),
    )

    cards = review_cards(s.user, s.tournament)

    assert [(c.league.abbrev, c.document.name, [r.team.name for r in c.rows]) for c in cards] == [
        (s.league.abbrev, "Poster", ["Amy", "Zed"]),
        (s.league.abbrev, "Zeta", ["Mia"]),
        ("RM", "Maze doc", ["Bob"]),
    ]


def test_card_done_counts_submitted_rows():
    s = Setup()
    _, alpha = s.team("Alpha")
    s.team("Beta")
    s.review(alpha, submitted_at=timezone.now())
    (card,) = review_cards(s.user, s.tournament)
    assert (card.done, card.total) == (1, 2)


def test_next_unfinished_skips_submitted_and_wraps():
    s = Setup()
    for name in ("A", "B", "C", "D"):
        s.team(name)
    for name in ("B", "D"):
        s.review(s.document.submissions.get(team__name=name), submitted_at=timezone.now())
    rows = s.rows()
    by_name = {r.team.name: r.team.pk for r in rows}

    assert next_unfinished(rows).team.name == "A"
    assert next_unfinished(rows, by_name["A"]).team.name == "C"
    assert next_unfinished(rows, by_name["C"]).team.name == "A"  # wraps, skips D
    assert next_unfinished(rows, by_name["B"]).team.name == "C"
    for row in rows:
        row.state = "submitted"
    assert next_unfinished(rows) is None


def test_neighbours_ends_are_none():
    s = Setup()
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


def test_fixed_query_count(django_assert_max_num_queries):
    s = Setup()
    other_league = make_rescue_league(s.tournament, abbrev="RM", order=s.league.order + 10)
    ReviewerFactory(user=s.user, league=other_league)
    other_doc = DocumentFactory(league=other_league, name="Maze doc")
    other_block = ReviewBlockFactory(league=other_league, document=other_doc)
    ReviewQuestionFactory(review_block=other_block)
    ReviewAssignmentFactory(
        review_block=other_block, reviewer=Reviewer.objects.get(user=s.user, league=other_league)
    )

    def add(i):
        _, sub = s.team(f"T{i}")
        s.review(sub, scores={str(s.questions[0].pk): 1})
        SubmissionFactory(
            team=TeamFactory(league=other_league, name=f"M{i}"),
            document=other_doc,
            submitted_at=timezone.now(),
        )

    add(0)
    s.league.teams.first().contacts.create(email=s.user.email, kind="mentor")  # a conflict
    for i in range(1, 3):
        add(i)
    with django_assert_max_num_queries(60) as small:
        review_cards(s.user, s.tournament)
    for i in range(3, 12):
        add(i)
    with django_assert_max_num_queries(len(small.captured_queries)):
        review_cards(s.user, s.tournament)
