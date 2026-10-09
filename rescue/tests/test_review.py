"""Regression tests for the review-rubric slice (rescue/review.py).

Scope: ``RescueReviewBlock``/``RescueReviewQuestion``/``RescueReviewAssignment``
model constraints and ``clean()`` validation, the
``validate_review_blocks_payload``/``sync_review_blocks`` config-builder
pair, ``_document_scores_for_league``/``compute_document_score``
(Olympic-trimmed-mean score computation), and ``rescue.ranking``'s
document-blend ranking mode.

View-level coverage for ``RescueReviewConfigView``,
``RescueDocumentReviewerListView``, ``RescueReviewAssignmentView``,
``RescueReviewStatusView``, and the reviewer queue/scoring form lives in
sibling files (``test_review_config_roster.py``,
``test_review_assignment_status.py``) -- this file is model/service-layer
only, no ``client`` fixture needed.
"""

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from rescue.models import (
    RescueDocumentReviewer,
    RescueRankingConfig,
    RescueReviewAssignment,
    RescueReviewBlock,
    RescueReviewQuestion,
    RescueRun,
)
from rescue.portal import get_or_create_team_profile
from rescue.ranking import compute_ranking
from rescue.review import (
    MINIMUM_REVIEWER,
    _document_scores_for_league,
    compute_document_score,
    sync_review_blocks,
    validate_review_blocks_payload,
)
from rescue.tests.factories import (
    RescueDocumentReviewerFactory,
    RescueDocumentReviewFactory,
    RescueReviewAssignmentFactory,
    RescueReviewBlockFactory,
    RescueReviewQuestionFactory,
    RescueRunFactory,
    RescueTeamDocumentFactory,
)
from rescue.tests.test_views import _run_stage

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _document_for(team, **kwargs):
    """A saved RescueTeamDocument for `team`, via the same
    get_or_create_team_profile() path the portal views use."""
    profile = get_or_create_team_profile(team)
    return RescueTeamDocumentFactory(profile=profile, **kwargs)


def _score_setup(weight=1):
    """One league with a single RescueReviewBlock (given `weight`) holding
    one 0-10 scale RescueReviewQuestion -- the fixed rubric shape items
    (6)(a)-(g) below score against."""
    league = LeagueFactory()
    block = RescueReviewBlockFactory(league=league, weight=weight)
    question = RescueReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    return league, block, question


def _submit_review(document, question, score, *, league, submitted=True):
    """One review from a freshly, currently-granted reviewer scoring
    `question` at `score` (submitted unless `submitted=False`). Returns
    the reviewer's User."""
    reviewer_user = UserFactory()
    RescueDocumentReviewerFactory(user=reviewer_user, league=league)
    RescueDocumentReviewFactory(
        document=document,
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


def test_review_block_league_client_key_must_be_unique():
    league = LeagueFactory()
    RescueReviewBlockFactory(league=league, client_key="b1")
    with pytest.raises(IntegrityError), transaction.atomic():
        RescueReviewBlockFactory(league=league, client_key="b1")


def test_review_block_same_client_key_allowed_across_leagues():
    RescueReviewBlockFactory(client_key="b1")
    other_league = LeagueFactory()
    RescueReviewBlockFactory(league=other_league, client_key="b1")  # must not raise
    assert RescueReviewBlock.objects.filter(client_key="b1").count() == 2


def test_review_question_block_client_key_must_be_unique():
    block = RescueReviewBlockFactory()
    RescueReviewQuestionFactory(review_block=block, client_key="q1")
    with pytest.raises(IntegrityError), transaction.atomic():
        RescueReviewQuestionFactory(review_block=block, client_key="q1")


def test_review_question_same_client_key_allowed_across_blocks():
    RescueReviewQuestionFactory(client_key="q1")
    other_block = RescueReviewBlockFactory()
    RescueReviewQuestionFactory(review_block=other_block, client_key="q1")  # must not raise
    assert RescueReviewQuestion.objects.filter(client_key="q1").count() == 2


def test_review_assignment_team_scoped_duplicate_rejected():
    block = RescueReviewBlockFactory()
    reviewer = RescueDocumentReviewerFactory(league=block.league)
    team = TeamFactory(league=block.league)
    RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    with pytest.raises(IntegrityError), transaction.atomic():
        RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)


def test_review_assignment_all_teams_duplicate_rejected():
    block = RescueReviewBlockFactory()
    reviewer = RescueDocumentReviewerFactory(league=block.league)
    RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=None)
    with pytest.raises(IntegrityError), transaction.atomic():
        RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=None)


def test_review_assignment_same_reviewer_block_different_teams_allowed():
    """A plain 3-field UniqueConstraint would collide on NULL `team`
    (all-teams) grants but MUST NOT collide when `team` differs -- the
    two partial-unique constraints (condition=team__isnull=False/True)
    exist precisely so this stays allowed."""
    block = RescueReviewBlockFactory()
    reviewer = RescueDocumentReviewerFactory(league=block.league)
    team_a = TeamFactory(league=block.league)
    team_b = TeamFactory(league=block.league)
    RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team_a)
    RescueReviewAssignmentFactory(
        review_block=block, reviewer=reviewer, team=team_b
    )  # must not raise
    assert RescueReviewAssignment.objects.filter(review_block=block, reviewer=reviewer).count() == 2


# ---------------------------------------------------------------------------
# Models: clean() validation
# ---------------------------------------------------------------------------


def test_review_question_clean_rejects_scale_least_equal_to_scale_most():
    block = RescueReviewBlockFactory()
    question = RescueReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=5, scale_most=5
    )
    with pytest.raises(ValidationError) as exc:
        question.full_clean()
    assert "scale_most" in exc.value.error_dict


def test_review_question_clean_rejects_scale_least_greater_than_scale_most():
    block = RescueReviewBlockFactory()
    question = RescueReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=10, scale_most=1
    )
    with pytest.raises(ValidationError) as exc:
        question.full_clean()
    assert "scale_most" in exc.value.error_dict


def test_review_question_clean_accepts_valid_scale_range():
    block = RescueReviewBlockFactory()
    question = RescueReviewQuestion(
        review_block=block, client_key="q1", title="Q", scale_least=1, scale_most=6
    )
    question.full_clean()  # must not raise


def test_review_assignment_clean_rejects_team_from_different_league():
    block = RescueReviewBlockFactory()
    reviewer = RescueDocumentReviewerFactory(league=block.league)
    other_team = TeamFactory()  # own LeagueFactory -> different league
    assignment = RescueReviewAssignment(review_block=block, reviewer=reviewer, team=other_team)
    with pytest.raises(ValidationError) as exc:
        assignment.full_clean()
    assert "team" in exc.value.error_dict


def test_review_assignment_clean_rejects_reviewer_granted_for_different_league():
    block = RescueReviewBlockFactory()
    other_reviewer = RescueDocumentReviewerFactory()  # own LeagueFactory -> different league
    assignment = RescueReviewAssignment(review_block=block, reviewer=other_reviewer)
    with pytest.raises(ValidationError) as exc:
        assignment.full_clean()
    assert "reviewer" in exc.value.error_dict


def test_review_assignment_clean_accepts_matching_league_team_and_reviewer():
    block = RescueReviewBlockFactory()
    reviewer = RescueDocumentReviewerFactory(league=block.league)
    team = TeamFactory(league=block.league)
    assignment = RescueReviewAssignment(review_block=block, reviewer=reviewer, team=team)
    assignment.full_clean()  # must not raise


# ---------------------------------------------------------------------------
# validate_review_blocks_payload
# ---------------------------------------------------------------------------


def test_validate_payload_accepts_well_formed_tree():
    assert validate_review_blocks_payload(_valid_payload()) == []


def test_validate_payload_rejects_non_list_top_level():
    assert validate_review_blocks_payload({"not": "a list"}) == ["blocks must be a JSON array."]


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


@pytest.mark.parametrize("weight", [-1, -0.5, "not-a-number"])
def test_validate_payload_rejects_bad_weight(weight):
    payload = _valid_payload()
    payload[0]["weight"] = weight
    errors = validate_review_blocks_payload(payload)
    assert any("'weight' must be a non-negative number" in e for e in errors)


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

    sync_review_blocks(league, payload)

    blocks = list(RescueReviewBlock.objects.filter(league=league).order_by("order"))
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
    sync_review_blocks(league, initial_payload)

    keep_block = RescueReviewBlock.objects.get(league=league, client_key="b1")
    drop_block = RescueReviewBlock.objects.get(league=league, client_key="b2")
    keep_pk = keep_block.pk
    drop_block_pk = drop_block.pk
    drop_question_pk = drop_block.questions.get().pk

    # An assignment on the block that's about to be dropped -- proves the
    # FK's on_delete=CASCADE actually fires through the queryset .delete()
    # in sync_review_blocks, not just a direct .delete() call.
    reviewer = RescueDocumentReviewerFactory(league=league)
    assignment = RescueReviewAssignmentFactory(review_block=drop_block, reviewer=reviewer)
    assignment_pk = assignment.pk

    second_payload = [
        {
            "client_key": "b1",
            "title": "Renamed",
            "questions": [{"client_key": "q1", "title": "Q1", "scale_least": 1, "scale_most": 6}],
        },
        {"client_key": "b3", "title": "New Block", "questions": []},
    ]
    sync_review_blocks(league, second_payload)

    keep_block.refresh_from_db()
    assert keep_block.pk == keep_pk  # updated in place, not recreated
    assert keep_block.title == "Renamed"

    assert not RescueReviewBlock.objects.filter(pk=drop_block_pk).exists()
    assert not RescueReviewQuestion.objects.filter(pk=drop_question_pk).exists()
    assert not RescueReviewAssignment.objects.filter(pk=assignment_pk).exists()

    assert RescueReviewBlock.objects.filter(
        league=league, client_key="b3", title="New Block"
    ).exists()
    assert RescueReviewBlock.objects.filter(league=league).count() == 2


# ---------------------------------------------------------------------------
# _document_scores_for_league / compute_document_score
# ---------------------------------------------------------------------------


def test_document_score_plain_average_below_minimum_reviewer_threshold():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    for score in (4, 6, 8):  # 3 reviewers (< MINIMUM_REVIEWER) -> plain average
        _submit_review(document, question, score, league=league)

    result = compute_document_score(team, league)
    assert result["block_titles"][0]["raw_score"] == Decimal(6)
    # sole team in the league -> normalizes against its own max -> 1.0
    assert result["score"] == Decimal(1)


def test_document_score_olympic_trims_min_and_max_at_minimum_reviewer_threshold():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    scores = [1, 5, 6, 7, 10]
    assert len(scores) == MINIMUM_REVIEWER
    for score in scores:
        _submit_review(document, question, score, league=league)

    result = compute_document_score(team, league)
    # (1+5+6+7+10 - 1 - 10) / (5 - 2) == 18 / 3 == 6, not the plain mean (5.8)
    assert result["block_titles"][0]["raw_score"] == Decimal(6)


def test_document_score_normalizes_against_league_max_raw_score():
    league, _block, question = _score_setup()
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)
    _submit_review(_document_for(team_a), question, 10, league=league)
    _submit_review(_document_for(team_b), question, 5, league=league)

    result_a = compute_document_score(team_a, league)
    result_b = compute_document_score(team_b, league)
    assert result_a["score"] == Decimal(1)
    assert result_b["score"] == Decimal("0.5")


def test_document_score_ignores_review_from_reviewer_since_revoked():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    reviewer_user = _submit_review(document, question, 10, league=league)
    RescueDocumentReviewer.objects.filter(user=reviewer_user, league=league).delete()

    result = compute_document_score(team, league)
    assert result["block_titles"][0]["raw_score"] == Decimal(0)
    assert result["score"] == Decimal(0)


def test_document_score_ignores_draft_review_without_submitted_at():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team)
    _submit_review(document, question, 10, league=league, submitted=False)

    result = compute_document_score(team, league)
    assert result["block_titles"][0]["raw_score"] == Decimal(0)
    assert result["score"] == Decimal(0)


def test_document_score_zero_weight_block_contributes_nothing():
    league, _block, question = _score_setup(weight=0)
    team = TeamFactory(league=league)
    document = _document_for(team)
    _submit_review(document, question, 10, league=league)

    result = compute_document_score(team, league)
    assert result["score"] == Decimal(0)
    assert result["block_titles"] == []


def test_document_score_team_without_any_document_gets_zero_result_not_a_crash():
    league, _block, question = _score_setup()
    team_with_doc = TeamFactory(league=league)
    team_without_doc = TeamFactory(league=league)
    _submit_review(_document_for(team_with_doc), question, 10, league=league)

    result = compute_document_score(team_without_doc, league)
    assert result["score"] == Decimal(0)
    assert result["block_titles"][0]["raw_score"] == Decimal(0)
    assert result["block_titles"][0]["normalized_score"] == Decimal(0)

    # the team that does have a document is unaffected by its neighbor.
    assert compute_document_score(team_with_doc, league)["score"] == Decimal(1)


def test_document_score_applies_penalty_percent_multiplier():
    league, _block, question = _score_setup()
    team = TeamFactory(league=league)
    document = _document_for(team, penalty_percent=20)
    _submit_review(document, question, 10, league=league)

    result = compute_document_score(team, league)
    # 10 * (100 - 20) / 100 == 8; sole team -> normalizes to itself -> 1.0
    assert result["block_titles"][0]["raw_score"] == Decimal(8)
    assert result["score"] == Decimal(1)


def test_document_scores_for_league_returns_zero_row_per_team_with_no_blocks():
    """No RescueReviewBlock at all for the league -> every team still
    gets a well-formed zero row, never a KeyError/crash."""
    league = LeagueFactory()
    team = TeamFactory(league=league)
    assert _document_scores_for_league(league) == {
        team.id: {"score": Decimal(0), "block_titles": []}
    }


# ---------------------------------------------------------------------------
# rescue.ranking.compute_ranking: MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT
# ---------------------------------------------------------------------------


def test_compute_ranking_document_blend_mode_mixes_in_compute_document_score():
    stage = _run_stage()
    league = stage.league
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    played = RescueRun.Status.SCORED
    RescueRunFactory(stage=stage, team=team_a, score=100, normalization_group="G", status=played)
    RescueRunFactory(stage=stage, team=team_b, score=50, normalization_group="G", status=played)

    block = RescueReviewBlockFactory(league=league, weight=1)
    question = RescueReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer_user = UserFactory()
    RescueDocumentReviewerFactory(user=reviewer_user, league=league)
    RescueDocumentReviewFactory(
        document=_document_for(team_a),
        reviewer=reviewer_user,
        scores={str(question.id): 5},
        submitted_at=timezone.now(),
    )
    RescueDocumentReviewFactory(
        document=_document_for(team_b),
        reviewer=reviewer_user,
        scores={str(question.id): 10},
        submitted_at=timezone.now(),
    )

    config = RescueRankingConfig(
        mode=RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT,
        best_n=5,
    )
    rows, mode, _best_n = compute_ranking(stage, config=config)

    assert mode == RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT
    row_a = next(r for r in rows if r.team == team_a)
    row_b = next(r for r in rows if r.team == team_b)
    # game: group max 100 -> A normalizes to 1.0, B to 0.5.
    # document: league max raw 10 -> A (raw 5) normalizes to 0.5, B (raw 10) to 1.0.
    # blend is 0.8 * game + 0.2 * document.
    assert row_a.final_score == Decimal("0.8") * Decimal(1) + Decimal("0.2") * Decimal("0.5")
    assert row_b.final_score == Decimal("0.8") * Decimal("0.5") + Decimal("0.2") * Decimal(1)
