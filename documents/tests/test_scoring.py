"""A league's document score: the weights, the trimmed mean and what a team without a review
gets."""

from decimal import Decimal

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory
from documents.models import MINIMUM_REVIEWER
from documents.scoring import (
    compute_document_scores,
    counting_documents,
    document_max_points,
    effective_weights,
    league_document_score,
    weight_problems,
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

pytestmark = pytest.mark.django_db


def _scored_document(league, name, weight, scores_by_team, *, counts=True, **fields):
    """A counting document with one 0-10 question; ``scores_by_team`` is ``{team: rating}``, one
    reviewer scoring every team."""
    fields.setdefault("requirement", "required")
    document = DocumentFactory(
        league=league, name=name, counts_toward_ranking=counts, ranking_weight=weight, **fields
    )
    block = ReviewBlockFactory(league=league, document=document, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    for team, rating in scores_by_team.items():
        ReviewFactory(
            submission=SubmissionFactory(team=team, document=document, submitted_at=timezone.now()),
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    return document


@pytest.fixture
def teams(league):
    return TeamFactory(league=league, name="Best"), TeamFactory(league=league, name="T")


def test_a_lone_counting_document_is_100(league, teams):
    best, team = teams
    _scored_document(league, "A", None, {best: 10, team: 8})
    assert weight_problems(league) == []
    scores = league_document_score(league)
    assert scores[best.pk] == Decimal(100)
    assert scores[team.pk] == Decimal(80)


def test_two_weighted_documents_add_up(league, teams):
    best, team = teams
    _scored_document(league, "A", Decimal("60"), {best: 10, team: 8})
    _scored_document(league, "B", Decimal("40"), {best: 10, team: 6})
    # Normalized against the league's best: 80% and 60%; 0.6 * 80 + 0.4 * 60.
    assert league_document_score(league)[team.pk] == Decimal(72)
    assert weight_problems(league) == []


def test_unscored_and_off_documents_do_not_count(league, teams):
    best, team = teams
    counting = _scored_document(league, "A", None, {best: 10, team: 5})
    _scored_document(league, "Review only", None, {best: 10}, counts=False)
    _scored_document(league, "Unscored", None, {best: 10}, scoring={"unscored": True})
    _scored_document(league, "Off", None, {best: 10}, requirement="off")
    assert counting_documents(league) == [counting]
    assert effective_weights(league) == {counting.pk: Decimal(100)}
    assert league_document_score(league)[team.pk] == Decimal(50)


def test_weights_that_miss_100_are_a_problem_but_totals_still_come(league, teams):
    best, team = teams
    _scored_document(league, "A", Decimal("40"), {best: 10, team: 10})
    _scored_document(league, "B", Decimal("30"), {best: 10, team: 10})
    assert weight_problems(league) == ["Weights add up to 70%, must be 100%."]
    assert league_document_score(league)[team.pk] == Decimal(70)


def test_several_counting_documents_each_need_a_weight(league, teams):
    best, _team = teams
    _scored_document(league, "A", Decimal("100"), {best: 10})
    _scored_document(league, "B", None, {best: 10})
    assert "B has no weight." in weight_problems(league)


def test_a_team_without_reviews_scores_zero_and_is_not_reviewed(league, teams):
    best, team = teams
    document = _scored_document(league, "A", None, {best: 10})
    entries = compute_document_scores(document)
    assert entries[team.pk] == {"score": Decimal(0), "reviewed": False}
    assert entries[best.pk]["reviewed"] is True
    assert league_document_score(league)[team.pk] == Decimal(0)


def test_five_reviewers_trim_the_highest_and_lowest(league):
    team = TeamFactory(league=league)
    document = DocumentFactory(
        league=league, name="A", requirement="required", score_mode="absolute"
    )
    block = ReviewBlockFactory(league=league, document=document, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    submission = SubmissionFactory(team=team, document=document, submitted_at=timezone.now())
    ratings = [0, 2, 4, 6, 10]
    assert len(ratings) == MINIMUM_REVIEWER
    for rating in ratings:
        reviewer = ReviewerFactory(league=league)
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
        ReviewFactory(
            submission=submission,
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    entry = compute_document_scores(document)[team.pk]
    assert entry["max_points"] == document_max_points(document) == Decimal(10)
    # (2 + 4 + 6) / 3 = 4; a plain average would give 4.4.
    assert entry["score"] == Decimal("4.00")


def test_below_five_reviewers_the_plain_average_counts(league):
    team = TeamFactory(league=league)
    document = DocumentFactory(
        league=league, name="A", requirement="required", score_mode="absolute"
    )
    block = ReviewBlockFactory(league=league, document=document, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    submission = SubmissionFactory(team=team, document=document, submitted_at=timezone.now())
    for rating in (4, 6, 8):
        reviewer = ReviewerFactory(league=league)
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
        ReviewFactory(
            submission=submission,
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    assert compute_document_scores(document)[team.pk]["score"] == Decimal("6.00")


def test_a_review_by_someone_without_a_reviewer_row_does_not_count(league):
    team = TeamFactory(league=league)
    document = _scored_document(league, "A", None, {})
    question = document.review_blocks.get().questions.get()
    ReviewFactory(
        submission=SubmissionFactory(team=team, document=document),
        scores={str(question.id): 10},
        submitted_at=timezone.now(),
    )
    assert compute_document_scores(document)[team.pk]["reviewed"] is False


def _multi_block_document(league, weights, ratings_by_team, penalties=None):
    """A normalized document with one 0-10 question per block; ``ratings_by_team`` maps a team
    to its rating per block."""
    document = DocumentFactory(league=league, requirement="required", counts_toward_ranking=True)
    reviewer = ReviewerFactory(league=league)
    questions = []
    for weight in weights:
        block = ReviewBlockFactory(league=league, document=document, weight=weight)
        questions.append(ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10))
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    for team, ratings in ratings_by_team.items():
        submission = SubmissionFactory(
            team=team,
            document=document,
            submitted_at=timezone.now(),
            penalty_percent=(penalties or {}).get(team, 0),
        )
        ReviewFactory(
            submission=submission,
            reviewer=reviewer.user,
            scores={str(q.id): r for q, r in zip(questions, ratings, strict=True)},
            submitted_at=timezone.now(),
        )
    return document


def test_a_normalized_score_is_a_weighted_average_never_over_100(league, teams):
    best, team = teams
    document = _multi_block_document(league, [1, 1, 1], {best: (10, 10, 10), team: (5, 5, 10)})
    scores = compute_document_scores(document)
    assert scores[best.pk]["score"] == Decimal(1)
    assert scores[team.pk]["score"] < 1
    assert league_document_score(league)[best.pk] == Decimal(100)


def test_block_weights_make_a_weighted_average(league, teams):
    best, team = teams
    document = _multi_block_document(league, [2, 1], {best: (10, 10), team: (5, 10)})
    # (2 * 0.5 + 1 * 1) / 3
    assert compute_document_scores(document)[team.pk]["score"] == Decimal(2) / Decimal(3)


def test_a_penalty_still_lowers_a_normalized_score(league, teams):
    best, team = teams
    document = _multi_block_document(
        league, [1, 1], {best: (10, 10), team: (10, 10)}, penalties={team: 50}
    )
    scores = compute_document_scores(document)
    assert scores[best.pk]["score"] == Decimal(1)
    assert scores[team.pk]["score"] == Decimal("0.5")
