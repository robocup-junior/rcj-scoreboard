"""Regression tests for the review rubric: models, the builder's validate/sync pair and the
score computation (documents/rubric.py, documents/scoring.py).

Scope: ``ReviewBlock``/``ReviewQuestion``/``ReviewAssignment`` model constraints and
``clean()`` validation, the ``validate_review_blocks_payload``/``sync_review_blocks``
config-builder pair and the document's score through its graph (what the reviews give each team).
View-level coverage of the Status and Reviewers tabs lives in
``test_review_assignment_status.py``, of the queue and scoring form in
``test_documents_review.py``; this file is model/service-layer only, no ``client`` fixture.
"""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import TeamFactory
from documents.models import (
    ReviewAssignment,
    ReviewQuestion,
)
from documents.rubric import validate_review_blocks_payload
from documents.tests.factories import (
    ReviewBlockFactory,
    ReviewerFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _valid_payload():
    return [
        {
            "client_key": "b1",
            "title": "Block 1",
            "weight": 2,
            "questions": [
                {"client_key": "q1", "title": "Q1", "scale_least": 1, "scale_most": 6},
                {
                    "client_key": "q2",
                    "title": "Q2",
                    "description": "notes",
                    "scale_least": 0,
                    "scale_most": 10,
                    "required": False,
                },
            ],
        },
        {"client_key": "b2", "title": "Block 2", "questions": []},
    ]


# ---------------------------------------------------------------------------
# Models: uniqueness constraints
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Models: clean() validation
# ---------------------------------------------------------------------------


def test_review_question_and_assignment_clean_validate_their_scale_and_league():
    block = ReviewBlockFactory()
    for least, most, valid in [(5, 5, False), (10, 1, False), (1, 6, True)]:
        question = ReviewQuestion(
            review_block=block, client_key="q1", title="Q", scale_least=least, scale_most=most
        )
        if valid:
            question.full_clean()
            continue
        with pytest.raises(ValidationError) as exc:
            question.full_clean()
        assert "scale_most" in exc.value.error_dict, (least, most)

    league = block.document.league
    reviewer = ReviewerFactory(league=league)
    team = TeamFactory(league=league)
    ReviewAssignment(
        review_block=block, reviewer=reviewer, team=team
    ).full_clean()  # must not raise
    # TeamFactory and ReviewerFactory make their own league: a different one.
    with pytest.raises(ValidationError) as exc:
        ReviewAssignment(review_block=block, reviewer=reviewer, team=TeamFactory()).full_clean()
    assert "team" in exc.value.error_dict
    with pytest.raises(ValidationError) as exc:
        ReviewAssignment(review_block=block, reviewer=ReviewerFactory()).full_clean()
    assert "reviewer" in exc.value.error_dict


# ---------------------------------------------------------------------------
# validate_review_blocks_payload
# ---------------------------------------------------------------------------


def _without(*path):
    def mutate(payload):
        target = payload[path[0]]
        for step in path[1:-1]:
            target = target[step]
        del target[path[-1]]

    return mutate


def _duplicate_block_key(payload):
    payload[1]["client_key"] = payload[0]["client_key"]


def _duplicate_question_key(payload):
    payload[0]["questions"][1]["client_key"] = payload[0]["questions"][0]["client_key"]


@pytest.mark.parametrize(
    "mutate,needles",
    [
        pytest.param(
            _without(0, "client_key"), ["missing or invalid 'client_key'"], id="block key"
        ),
        pytest.param(_duplicate_block_key, ["duplicate client_key"], id="duplicate block key"),
        pytest.param(
            _without(0, "title"), ["Block 1", "missing or invalid 'title'"], id="block title"
        ),
        pytest.param(
            _without(0, "questions", 0, "client_key"),
            ["question 1", "client_key"],
            id="question key",
        ),
        pytest.param(
            _duplicate_question_key,
            ["question 2", "duplicate client_key"],
            id="duplicate question key",
        ),
        pytest.param(
            _without(0, "questions", 0, "title"),
            ["question 1", "missing or invalid 'title'"],
            id="question title",
        ),
    ],
)
def test_validate_payload_rejects_missing_or_duplicate_keys_and_titles(mutate, needles):
    payload = _valid_payload()
    mutate(payload)
    errors = validate_review_blocks_payload(payload)
    assert any(all(needle in e for needle in needles) for e in errors)


@pytest.mark.parametrize(
    "least,most",
    [
        (6, 1),  # least > most
        (5, 5),  # least == most
        ("1", 6),  # non-int least
        (1, "6"),  # non-int most
    ],
)
def test_validate_payload_rejects_bad_scale_bounds(least, most):
    payload = _valid_payload()
    payload[0]["questions"][0]["scale_least"] = least
    payload[0]["questions"][0]["scale_most"] = most
    errors = validate_review_blocks_payload(payload)
    assert any("scale_least" in e and "scale_most" in e for e in errors)


@pytest.mark.parametrize(
    "weight", [-1, -0.5, "not-a-number", float("nan"), float("inf"), 10000, 123456]
)
def test_validate_payload_rejects_bad_weight(weight):
    payload = _valid_payload()
    payload[0]["weight"] = weight
    errors = validate_review_blocks_payload(payload)
    assert any("'weight' must be a non-negative number" in e for e in errors)


def test_validate_payload_rejects_titles_longer_than_their_columns():
    payload = _valid_payload()
    payload[0]["title"] = "x" * 201
    payload[0]["questions"][0]["title"] = "y" * 301
    errors = validate_review_blocks_payload(payload)
    assert any("Block 1: 'title' must be at most 200" in e for e in errors)
    assert any("question 1: 'title' must be at most 300" in e for e in errors)


def _rubric(levels):
    return [
        {
            "client_key": "b1",
            "title": "Block",
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Question",
                    "scale_least": 0,
                    "scale_most": 5,
                    "levels": levels,
                }
            ],
        }
    ]


@pytest.mark.parametrize("points", [0.5, float("nan"), float("inf")])
def test_validate_payload_rejects_fractional_or_non_finite_level_points(points):
    errors = validate_review_blocks_payload(
        _rubric([{"label": "No", "points": 0}, {"label": "Half", "points": points}])
    )
    assert any("whole numbers" in e for e in errors)


# ---------------------------------------------------------------------------
# sync_review_blocks
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# a document's score through its graph (``scores_for_document``)
# ---------------------------------------------------------------------------
