"""Tests for the review-rubric config builder (RescueReviewConfigView) in
rescue/review.py.

Scope: view-layer behaviour only (GET seeding, POST validation/persistence,
role gating). Model-level
validate_review_blocks_payload/sync_review_blocks coverage lives in
rescue/tests/test_review.py; this file exercises them only through the
views that call them.
"""

import html
import json
from decimal import Decimal

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    TournamentFactory,
)
from rescue.models import RescueReviewBlock
from rescue.tests.factories import (
    RescueReviewBlockFactory,
    RescueReviewQuestionFactory,
)
from rescue.tests.test_views import _member, _rescue_league, _staff

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _review_config_url(tournament, league):
    return reverse(
        "rescue:document_review_config",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _valid_payload():
    return [
        {
            "client_key": "b1",
            "title": "Presentation",
            "weight": 2,
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Clarity",
                    "description": "<p>How clear was it?</p>",
                    "scale_least": 1,
                    "scale_most": 6,
                    "required": True,
                }
            ],
        }
    ]


# ---------------------------------------------------------------------------
# RescueReviewConfigView: GET seeding
# ---------------------------------------------------------------------------


def test_review_config_get_seeds_context_from_existing_blocks_and_questions(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    block = RescueReviewBlockFactory(
        league=league, client_key="b1", title="Block One", weight=Decimal("2.50")
    )
    RescueReviewQuestionFactory(
        review_block=block,
        client_key="q1",
        title="Q1",
        description="desc",
        scale_least=1,
        scale_most=6,
        required=True,
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["seed"] == [
        {
            "client_key": "b1",
            "title": "Block One",
            "weight": 2.5,
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Q1",
                    "description": "desc",
                    "scale_least": 1,
                    "scale_most": 6,
                    "required": True,
                }
            ],
        }
    ]
    assert resp.context["errors"] == []


def test_review_config_get_seed_empty_when_no_blocks_exist(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["seed"] == []


# ---------------------------------------------------------------------------
# RescueReviewConfigView: POST
# ---------------------------------------------------------------------------


def test_review_config_post_valid_json_saves_and_redirects(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code in (302, 303)
    assert resp["Location"] == _review_config_url(tournament, league)

    block = RescueReviewBlock.objects.get(league=league, client_key="b1")
    assert block.title == "Presentation"
    assert block.weight == Decimal("2")
    question = block.questions.get(client_key="q1")
    assert question.title == "Clarity"
    assert question.scale_least == 1
    assert question.scale_most == 6


def test_review_config_post_valid_json_removes_blocks_missing_from_payload(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueReviewBlockFactory(league=league, client_key="stale", title="Stale block")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code in (302, 303)
    assert not RescueReviewBlock.objects.filter(league=league, client_key="stale").exists()
    assert RescueReviewBlock.objects.filter(league=league, client_key="b1").exists()


def test_review_config_post_invalid_json_rerenders_with_invalid_json_error(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": "{not valid json"})
    assert resp.status_code == 400
    errors = resp.context["errors"]
    assert any("Invalid JSON" in error for error in errors)
    assert b"data-error-summary" in resp.content
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def test_review_config_post_invalid_shape_rerenders_with_validation_errors(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = [{"title": "Missing client_key", "questions": []}]
    resp = client.post(_review_config_url(tournament, league), {"blocks_json": json.dumps(payload)})
    assert resp.status_code == 400
    errors = resp.context["errors"]
    assert errors
    assert any("client_key" in error for error in errors)
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def _saved_review_block(league):
    block = RescueReviewBlockFactory(league=league, client_key="saved", title="Saved block")
    RescueReviewQuestionFactory(review_block=block, client_key="sq", title="Saved question")


def test_review_config_failed_save_reseeds_builder_with_submitted_blocks(client):
    """A failed save keeps the host's unsaved edits in the builder instead
    of reseeding it from the saved rows (same idea as the document config)."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    payload = _valid_payload()
    payload.append({"client_key": "b2", "title": "", "weight": 1, "questions": []})

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": json.dumps(payload)})

    assert resp.status_code == 400
    assert resp.context["seed"] == payload
    assert b"data-start-json" not in resp.content


@pytest.mark.parametrize(
    "blocks_json",
    ["[", "{}", "[null]", '[{"client_key": "b", "title": "B", "questions": "x"}]'],
    ids=["unparseable", "not-a-list", "null-block", "questions-not-a-list"],
)
def test_review_config_failed_save_builder_cannot_load_reopens_raw_json(client, blocks_json):
    """JSON the builder cannot load keeps the saved seed and reopens the
    submitted text in the raw editor, so saving again does not write ``[]``."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": blocks_json})

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_review_config_failed_raw_editor_save_stays_in_raw_editor(client):
    """The builder keeps only the keys it models, so a failed save from the
    raw editor reopens there with the exact text."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    payload = _valid_payload()
    payload[0]["title"] = ""
    payload[0]["note"] = "only in raw JSON"
    blocks_json = json.dumps(payload, indent=2)

    resp = client.post(
        _review_config_url(tournament, league),
        {"blocks_json": blocks_json, "blocks_editor": "json"},
    )

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_review_config_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_staff(tournament, "rescue.judge"))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 403


def test_review_config_judge_forbidden_post(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_staff(tournament, "rescue.judge"))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code == 403
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def test_review_config_anonymous_get_denied(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 404
