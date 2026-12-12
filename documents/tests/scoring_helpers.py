"""Helpers shared between tests, moved out of ``test_scoring``."""

from django.utils import timezone

from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)


def _scored_document(league, name, weight, scores_by_team, *, counts=True, **fields):
    """A counting document with one 0-10 question; ``scores_by_team`` is ``{team: rating}``, one
    reviewer scoring every team."""
    fields.setdefault("requirement", "required")
    document = DocumentFactory(
        league=league, name=name, counts_toward_ranking=counts, ranking_weight=weight, **fields
    )
    block = ReviewBlockFactory(document=document, weight=1)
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
