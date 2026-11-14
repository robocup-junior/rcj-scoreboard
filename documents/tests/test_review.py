"""Regression tests for the review rubric: models, the builder's validate/sync pair and the
score computation (documents/rubric.py, documents/scoring.py).

Scope: ``ReviewBlock``/``ReviewQuestion``/``ReviewAssignment`` model constraints and
``clean()`` validation, the ``validate_review_blocks_payload``/``sync_review_blocks``
config-builder pair and ``compute_document_scores`` (Olympic-trimmed-mean score computation).
View-level coverage of the Status and Reviewers tabs lives in
``test_review_assignment_status.py``, of the queue and scoring form in
``test_documents_review.py``; this file is model/service-layer only, no ``client`` fixture.
"""

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from documents.models import (
    MINIMUM_REVIEWER,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
)
from documents.rubric import sync_review_blocks, validate_review_blocks_payload
from documents.scoring import compute_document_scores
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    first_document,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _document_for(team, **kwargs):
    """A submitted Submission for `team`."""
    kwargs.setdefault("submitted_at", timezone.now())
    return SubmissionFactory(team=team, **kwargs)


def _score_setup(weight=1):
    """One league with a single ReviewBlock (given `weight`) holding
    one 0-10 scale ReviewQuestion -- the fixed rubric shape items
    (6)(a)-(g) below score against."""
    league = LeagueFactory()
    block = ReviewBlockFactory(league=league, weight=weight)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    return league, block, question


def _submit_review(document, question, score, *, league, submitted=True):
    """One review from a freshly, currently-granted reviewer scoring
    `question` at `score` (submitted unless `submitted=False`). Returns
    the reviewer's User."""
    reviewer_user = UserFactory()
    row = ReviewerFactory(user=reviewer_user, league=league)
    ReviewAssignmentFactory(review_block=question.review_block, reviewer=row)
    ReviewFactory(
        submission=document,
        reviewer=reviewer_user,
        scores={str(question.id): score},
        submitted_at=timezone.now() if submitted else None,
    )
    return reviewer_user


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


def test_review_block_client_key_must_be_unique_within_a_document():
    document = DocumentFactory()
    ReviewBlockFactory(document=document, client_key="b1")
    with pytest.raises(IntegrityError), transaction.atomic():
        ReviewBlockFactory(document=document, client_key="b1")


def test_review_block_same_client_key_allowed_across_documents():
    ReviewBlockFactory(client_key="b1")
    ReviewBlockFactory(client_key="b1")  # must not raise
    assert ReviewBlock.objects.filter(client_key="b1").count() == 2


def test_review_question_block_client_key_must_be_unique():
    block = ReviewBlockFactory()
    ReviewQuestionFactory(review_block=block, client_key="q1")
    with pytest.raises(IntegrityError), transaction.atomic():
        ReviewQuestionFactory(review_block=block, client_key="q1")


def test_review_question_same_client_key_allowed_across_blocks():
    ReviewQuestionFactory(client_key="q1")
    other_block = ReviewBlockFactory()
    ReviewQuestionFactory(review_block=other_block, client_key="q1")  # must not raise
    assert ReviewQuestion.objects.filter(client_key="q1").count() == 2


def test_review_assignment_team_scoped_duplicate_rejected():
    block = ReviewBlockFactory()
    reviewer = ReviewerFactory(league=block.document.league)
    team = TeamFactory(league=block.document.league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    with pytest.raises(IntegrityError), transaction.atomic():
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)


def test_review_assignment_all_teams_duplicate_rejected():
    block = ReviewBlockFactory()
    reviewer = ReviewerFactory(league=block.document.league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=None)
    with pytest.raises(IntegrityError), transaction.atomic():
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=None)


def test_review_assignment_same_reviewer_block_different_teams_allowed():
    """A plain 3-field UniqueConstraint would collide on NULL `team`
    (all-teams) grants but MUST NOT collide when `team` differs -- the
    two partial-unique constraints (condition=team__isnull=False/True)
    exist precisely so this stays allowed."""
    block = ReviewBlockFactory()
    reviewer = ReviewerFactory(league=block.document.league)
    team_a = TeamFactory(league=block.document.league)
    team_b = TeamFactory(league=block.document.league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team_a)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team_b)  # must not raise
    assert ReviewAssignment.objects.filter(review_block=block, reviewer=reviewer).count() == 2


# ---------------------------------------------------------------------------
# Models: clean() validation
# ---------------------------------------------------------------------------


def test_review_question_clean_rejects_scale_least_equal_to_scale_most():
    block = ReviewBlockFactory()
    question = ReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=5, scale_most=5
    )
    with pytest.raises(ValidationError) as exc:
        question.full_clean()
    assert "scale_most" in exc.value.error_dict


def test_review_question_clean_rejects_scale_least_greater_than_scale_most():
    block = ReviewBlockFactory()
    question = ReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=10, scale_most=1
    )
    with pytest.raises(ValidationError) as exc:
        question.full_clean()
    assert "scale_most" in exc.value.error_dict


def test_review_question_clean_accepts_valid_scale_range():
    block = ReviewBlockFactory()
    question = ReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=1, scale_most=6
    )
    question.full_clean()  # must not raise


def test_review_assignment_clean_rejects_team_from_different_league():
    block = ReviewBlockFactory()
    reviewer = ReviewerFactory(league=block.document.league)
    other_team = TeamFactory()  # own LeagueFactory -> different league
    assignment = ReviewAssignment(review_block=block, reviewer=reviewer, team=other_team)
    with pytest.raises(ValidationError) as exc:
        assignment.full_clean()
    assert "team" in exc.value.error_dict


def test_review_assignment_clean_rejects_reviewer_granted_for_different_league():
    block = ReviewBlockFactory()
    other_reviewer = ReviewerFactory()  # own LeagueFactory -> different league
    assignment = ReviewAssignment(review_block=block, reviewer=other_reviewer)
    with pytest.raises(ValidationError) as exc:
        assignment.full_clean()
    assert "reviewer" in exc.value.error_dict


def test_review_assignment_clean_accepts_matching_league_team_and_reviewer():
    block = ReviewBlockFactory()
    reviewer = ReviewerFactory(league=block.document.league)
    team = TeamFactory(league=block.document.league)
    assignment = ReviewAssignment(review_block=block, reviewer=reviewer, team=team)
    assignment.full_clean()  # must not raise


# ---------------------------------------------------------------------------
# validate_review_blocks_payload
# ---------------------------------------------------------------------------


def test_validate_payload_accepts_well_formed_tree():
    assert validate_review_blocks_payload(_valid_payload()) == []


def test_validate_payload_rejects_missing_block_client_key():
    payload = _valid_payload()
    del payload[0]["client_key"]
    errors = validate_review_blocks_payload(payload)
    assert any("missing or invalid 'client_key'" in e for e in errors)


def test_validate_payload_rejects_duplicate_block_client_key():
    payload = _valid_payload()
    payload[1]["client_key"] = payload[0]["client_key"]
    errors = validate_review_blocks_payload(payload)
    assert any("duplicate client_key" in e for e in errors)


def test_validate_payload_rejects_missing_block_title():
    payload = _valid_payload()
    del payload[0]["title"]
    errors = validate_review_blocks_payload(payload)
    assert any(e.startswith("Block 1") and "missing or invalid 'title'" in e for e in errors)


def test_validate_payload_rejects_missing_question_client_key():
    payload = _valid_payload()
    del payload[0]["questions"][0]["client_key"]
    errors = validate_review_blocks_payload(payload)
    assert any("question 1" in e and "client_key" in e for e in errors)


def test_validate_payload_rejects_duplicate_question_client_key():
    payload = _valid_payload()
    payload[0]["questions"][1]["client_key"] = payload[0]["questions"][0]["client_key"]
    errors = validate_review_blocks_payload(payload)
    assert any("question 2" in e and "duplicate client_key" in e for e in errors)


def test_validate_payload_rejects_missing_question_title():
    payload = _valid_payload()
    del payload[0]["questions"][0]["title"]
    errors = validate_review_blocks_payload(payload)
    assert any("question 1" in e and "missing or invalid 'title'" in e for e in errors)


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


def test_validate_payload_accepts_the_largest_weight_the_column_holds():
    payload = _valid_payload()
    payload[0]["weight"] = 9999.99
    assert validate_review_blocks_payload(payload) == []


def test_validate_payload_rejects_titles_longer_than_their_columns():
    payload = _valid_payload()
    payload[0]["title"] = "x" * 201
    payload[0]["questions"][0]["title"] = "y" * 301
    errors = validate_review_blocks_payload(payload)
    assert any("Block 1: 'title' must be at most 200" in e for e in errors)
    assert any("question 1: 'title' must be at most 300" in e for e in errors)


# ---------------------------------------------------------------------------
# sync_review_blocks
# ---------------------------------------------------------------------------


def test_sync_creates_blocks_and_questions_with_correct_field_values():
    league = LeagueFactory()
    payload = [
        {
            "client_key": "b1",
            "title": "Block One",
            "weight": 2,
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Q1",
                    "description": "<script>alert(1)</script>Plain <strong>bold</strong>",
                    "scale_least": 0,
                    "scale_most": 10,
                    "required": False,
                },
            ],
        },
        {
            "client_key": "b2",
            "title": "Block Two",
            "questions": [
                {"client_key": "q2a", "title": "Q2a", "scale_least": 1, "scale_most": 6},
                {"client_key": "q2b", "title": "Q2b", "scale_least": 1, "scale_most": 6},
            ],
        },
    ]

    sync_review_blocks(DocumentFactory(league=league), payload)

    blocks = list(ReviewBlock.objects.filter(document__league=league).order_by("order"))
    assert [b.client_key for b in blocks] == ["b1", "b2"]
    b1, b2 = blocks
    assert b1.title == "Block One"
    assert b1.weight == Decimal("2")
    assert b1.order == 0
    assert b2.title == "Block Two"
    assert b2.weight == Decimal("1")  # default, since payload omitted "weight"
    assert b2.order == 1

    q1 = b1.questions.get(client_key="q1")
    assert q1.title == "Q1"
    # sanitize_host_html: <script> is not an allowed tag and is stripped,
    # but its inner text survives; <strong> is an allowed tag and is kept.
    assert "<script>" not in q1.description
    assert "alert(1)" in q1.description
    assert "<strong>bold</strong>" in q1.description
    assert q1.scale_least == 0
    assert q1.scale_most == 10
    assert q1.required is False
    assert q1.order == 0

    q2a = b2.questions.get(client_key="q2a")
    q2b = b2.questions.get(client_key="q2b")
    assert q2a.order == 0
    assert q2b.order == 1
    assert q2a.required is True  # default, since payload omitted "required"


def test_sync_again_updates_in_place_deletes_dropped_cascades_and_adds_new():
    league = LeagueFactory()
    initial_payload = [
        {
            "client_key": "b1",
            "title": "Keep Me",
            "questions": [{"client_key": "q1", "title": "Q1", "scale_least": 1, "scale_most": 6}],
        },
        {
            "client_key": "b2",
            "title": "Drop Me",
            "questions": [{"client_key": "q2", "title": "Q2", "scale_least": 1, "scale_most": 6}],
        },
    ]
    config = DocumentFactory(league=league)
    sync_review_blocks(config, initial_payload)

    keep_block = ReviewBlock.objects.get(document__league=league, client_key="b1")
    drop_block = ReviewBlock.objects.get(document__league=league, client_key="b2")
    keep_pk = keep_block.pk
    drop_block_pk = drop_block.pk
    drop_question_pk = drop_block.questions.get().pk

    # An assignment on the block that's about to be dropped -- proves the
    # FK's on_delete=CASCADE actually fires through the queryset .delete()
    # in sync_review_blocks, not just a direct .delete() call.
    reviewer = ReviewerFactory(league=league)
    assignment = ReviewAssignmentFactory(review_block=drop_block, reviewer=reviewer)
    assignment_pk = assignment.pk

    second_payload = [
        {
            "client_key": "b1",
            "title": "Renamed",
            "questions": [{"client_key": "q1", "title": "Q1", "scale_least": 1, "scale_most": 6}],
        },
        {"client_key": "b3", "title": "New Block", "questions": []},
    ]
    sync_review_blocks(config, second_payload)

    keep_block.refresh_from_db()
    assert keep_block.pk == keep_pk  # updated in place, not recreated
    assert keep_block.title == "Renamed"

    assert not ReviewBlock.objects.filter(pk=drop_block_pk).exists()
    assert not ReviewQuestion.objects.filter(pk=drop_question_pk).exists()
    assert not ReviewAssignment.objects.filter(pk=assignment_pk).exists()

    assert ReviewBlock.objects.filter(
        document__league=league, client_key="b3", title="New Block"
    ).exists()
    assert ReviewBlock.objects.filter(document__league=league).count() == 2


# ---------------------------------------------------------------------------
# compute_document_scores
# ---------------------------------------------------------------------------


def _league_scores(league):
    """The league's document (its first) scored, as the Rescue ranking reads it."""
    return compute_document_scores(first_document(league))


def test_document_score_plain_average_below_minimum_reviewer_threshold():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    other = TeamFactory(league=league)
    document = _document_for(team)
    for score in (4, 6, 8):  # 3 reviewers (< MINIMUM_REVIEWER) -> plain average
        _submit_review(document, question, score, league=league)
    _submit_review(_document_for(other), question, 3, league=league)

    result = _league_scores(league)
    # the team's average is 6, the other team's 3
    assert result[team.id]["score"] == Decimal(1)
    assert result[other.id]["score"] == Decimal("0.5")


def test_document_score_olympic_trims_min_and_max_at_minimum_reviewer_threshold():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    other = TeamFactory(league=league)
    document = _document_for(team)
    scores = [1, 5, 6, 7, 10]
    assert len(scores) == MINIMUM_REVIEWER
    for score in scores:
        _submit_review(document, question, score, league=league)
    _submit_review(_document_for(other), question, 3, league=league)

    result = _league_scores(league)
    # (1+5+6+7+10 - 1 - 10) / (5 - 2) == 18 / 3 == 6, not the plain mean (5.8); 3 / 6 == 0.5
    assert result[team.id]["score"] == Decimal(1)
    assert result[other.id]["score"] == Decimal("0.5")


def test_document_score_normalizes_against_league_max_raw_score():
    league, _block, question = _score_setup()
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)
    _submit_review(_document_for(team_a), question, 10, league=league)
    _submit_review(_document_for(team_b), question, 5, league=league)

    scores = _league_scores(league)
    result_a, result_b = scores[team_a.id], scores[team_b.id]
    assert result_a["score"] == Decimal(1)
    assert result_b["score"] == Decimal("0.5")


def test_document_score_ignores_review_from_reviewer_since_revoked():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    reviewer_user = _submit_review(document, question, 10, league=league)
    Reviewer.objects.filter(user=reviewer_user, league=league).delete()

    result = _league_scores(league)[team.id]
    assert result["score"] == Decimal(0)


def test_document_score_ignores_draft_review_without_submitted_at():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    _submit_review(document, question, 10, league=league, submitted=False)

    result = _league_scores(league)[team.id]
    assert result["score"] == Decimal(0)


def test_document_score_zero_weight_block_contributes_nothing():
    league, _block, question = _score_setup(weight=0)
    team = TeamFactory(league=league)
    document = _document_for(team)
    _submit_review(document, question, 10, league=league)

    result = _league_scores(league)[team.id]
    assert result["score"] == Decimal(0)


def test_document_score_team_without_any_document_gets_zero_result_not_a_crash():
    league, _block, question = _score_setup()
    team_with_doc = TeamFactory(league=league)
    team_without_doc = TeamFactory(league=league)
    _submit_review(_document_for(team_with_doc), question, 10, league=league)

    result = _league_scores(league)[team_without_doc.id]
    assert result["score"] == Decimal(0)

    # the team that does have a document is unaffected by its neighbor.
    assert _league_scores(league)[team_with_doc.id]["score"] == Decimal(1)


def test_document_score_applies_penalty_percent_multiplier():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    other = TeamFactory(league=league)
    _submit_review(_document_for(team, penalty_percent=20), question, 10, league=league)
    _submit_review(_document_for(other), question, 10, league=league)

    scores = _league_scores(league)
    # 10 * (100 - 20) / 100 == 8 against the other team's 10
    assert scores[team.id]["score"] == Decimal("0.8")
    assert scores[other.id]["score"] == Decimal(1)


def test_document_scores_for_league_returns_zero_row_per_team_with_no_blocks():
    """No ReviewBlock at all for the league -> every team still
    gets a well-formed zero row, never a KeyError/crash."""
    league = LeagueFactory()
    team = TeamFactory(league=league)
    DocumentFactory(league=league)
    assert _league_scores(league) == {team.id: {"score": Decimal(0), "reviewed": False}}
