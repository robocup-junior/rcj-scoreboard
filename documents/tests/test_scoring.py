"""Which documents count in a league's ranking and what the reviews give a team (the provider the
scoring graph reads; the graph's own arithmetic is in ``test_scoring_graphs_bundled``)."""

from decimal import Decimal

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory
from documents.graphs.rubric import scores_for_document
from documents.scoring import counting_documents
from documents.tests.factories import ReviewFactory, SubmissionFactory
from documents.tests.scoring_helpers import _scored_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def teams(league):
    return TeamFactory(league=league, name="Best"), TeamFactory(league=league, name="T")


def test_unscored_and_off_documents_do_not_count(league, teams):
    best, _team = teams
    counting = _scored_document(league, "A", {best: 10})
    _scored_document(league, "Review only", {best: 10}, counts=False)
    _scored_document(league, "Unscored", {best: 10}, scoring={"unscored": True})
    _scored_document(league, "Off", {best: 10}, requirement="off")
    assert counting_documents(league) == [counting]


def test_a_team_without_reviews_scores_zero_and_is_not_reviewed(league, teams):
    best, team = teams
    document = _scored_document(league, "A", {best: 10})
    entries = scores_for_document(document)
    assert entries[team.pk] == {"score": Decimal(0), "reviewed": False, "max_points": Decimal(10)}
    assert entries[best.pk] == {"score": Decimal(10), "reviewed": True, "max_points": Decimal(10)}


def test_a_review_by_someone_without_a_reviewer_row_does_not_count(league):
    team = TeamFactory(league=league)
    document = _scored_document(league, "A", {})
    question = document.review_blocks.get().questions.get()
    ReviewFactory(
        submission=SubmissionFactory(team=team, document=document),
        scores={str(question.id): 10},
        submitted_at=timezone.now(),
    )
    assert scores_for_document(document)[team.pk]["reviewed"] is False
