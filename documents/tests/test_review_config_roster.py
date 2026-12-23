"""Tests for the Rubric tab of the document editor: one POST of the settings page saves
settings, blocks and rubric together (documents/items.py, documents/rubric.py).

Scope: view-layer behaviour only (GET seeding, POST validation/persistence,
role gating). Model-level
validate_review_blocks_payload/sync_review_blocks coverage lives in
documents/tests/test_review.py; this file exercises them only through the
views that call them.
"""

import html
import json
from decimal import Decimal

import pytest
from django.urls import reverse

from core.tests.factories import TournamentFactory, make_rescue_league
from documents.models import ReviewBlock
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    login_host,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def build_world():
    tournament = TournamentFactory(is_public=False)
    return {"tournament": tournament, "league": make_rescue_league(tournament)}


world = module_world(build_world)


def _editor(tournament, league, **fields):
    """The settings page of the league's document and a POST body for it that changes nothing."""
    config = DocumentFactory(league=league, **fields)
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    data = {
        "name": config.name,
        "description": "",
        "requirement": config.requirement,
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "0",
        "scoring_bonus_points": "0",
    }
    return config, url, data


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
                    "levels": None,
                }
            ],
        }
    ]


def _rubric_textarea(resp):
    page = resp.content.decode().split('name="rubric_json"', 1)[1]
    return page.split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]


def _saved_review_block(league, config):
    block = ReviewBlockFactory(
        league=league, document=config, client_key="saved", title="Saved block"
    )
    ReviewQuestionFactory(review_block=block, client_key="sq", title="Saved question")


@pytest.mark.sweep
def test_the_editor_seeds_the_rubric_and_opens_on_the_requested_tab(client, world):
    tournament, league = world["tournament"], world["league"]
    config, url, _ = _editor(tournament, league)
    block = ReviewBlockFactory(
        league=league,
        document=config,
        client_key="b1",
        title="Block One",
        weight=Decimal("2.50"),
    )
    ReviewQuestionFactory(
        review_block=block,
        client_key="q1",
        title="Q1",
        description="desc",
        scale_least=1,
        scale_most=6,
        required=True,
    )
    login_host(client, tournament)

    resp = client.get(url)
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
                    "levels": None,
                }
            ],
        }
    ]
    assert resp.context["rubric_errors"] == []
    assert resp.context["tab"] == "general"
    assert client.get(url + "?tab=rubric").context["tab"] == "rubric"
    assert client.get(url + "?tab=nonsense").context["tab"] == "general"


@pytest.mark.sweep
def test_one_post_saves_settings_blocks_and_rubric_and_no_rubric_json_leaves_it_alone(
    client, world
):
    tournament, league = world["tournament"], world["league"]
    config, url, data = _editor(tournament, league)
    ReviewBlockFactory(document=config, client_key="stale", title="Stale block")
    blocks = [{"block_id": "b1", "title": "Hand-in", "questions": []}]
    login_host(client, tournament)

    resp = client.post(
        url,
        data
        | {
            "name": "Renamed",
            "blocks_json": json.dumps(blocks),
            "rubric_json": json.dumps(_valid_payload()),
            "rubric_editor": "visual",
        },
    )

    assert resp.status_code == 302
    config.refresh_from_db()
    assert config.name == "Renamed"
    assert config.blocks == blocks
    assert not ReviewBlock.objects.filter(document=config, client_key="stale").exists()
    block = ReviewBlock.objects.get(document=config, client_key="b1")
    assert block.title == "Presentation"
    assert block.weight == Decimal("2")
    question = block.questions.get(client_key="q1")
    assert (question.title, question.scale_least, question.scale_most) == ("Clarity", 1, 6)

    for posted in ({}, {"rubric_json": ""}, {"rubric_json": "  \n"}):
        resp = client.post(url, data | {"name": "Again"} | posted)
        assert resp.status_code == 302
        config.refresh_from_db()
        assert config.name == "Again"
        assert ReviewBlock.objects.filter(document=config, client_key="b1").exists(), posted

    # With nothing that sent the host there, a save returns to the hub.
    resp = client.post(url + "?tab=rubric", data | {"rubric_json": json.dumps(_valid_payload())})
    assert resp.status_code == 302
    assert resp["Location"] == reverse("documents:hub", kwargs={"slug": tournament.slug})


def test_a_rejected_post_saves_nothing_and_reopens_the_tab_that_failed(client, world):
    tournament, league = world["tournament"], world["league"]
    config, url, data = _editor(tournament, league, name="Original")
    _saved_review_block(league, config)
    login_host(client, tournament)

    def saved_only():
        config.refresh_from_db()
        assert config.name == "Original"
        keys = ReviewBlock.objects.filter(document=config).values_list("client_key", flat=True)
        assert list(keys) == ["saved"]

    payload = _valid_payload()
    payload.append({"title": "Missing client_key", "questions": []})
    resp = client.post(url, data | {"name": "Renamed", "rubric_json": json.dumps(payload)})
    assert resp.status_code == 400
    saved_only()
    assert resp.context["tab"] == "rubric"
    assert any("client_key" in error for error in resp.context["rubric_errors"])
    assert resp.context["seed"] == payload
    assert resp.context["form"]["name"].value() == "Renamed"
    assert b"data-error-summary" in resp.content

    resp = client.post(
        url,
        data | {"late_penalty_percent": "x", "rubric_json": json.dumps(_valid_payload())},
    )
    assert resp.status_code == 400
    assert resp.context["tab"] == "general", "an invalid setting"
    assert resp.context["seed"] == _valid_payload()
    saved_only()

    resp = client.post(url, data | {"blocks_json": "[{"})
    assert resp.status_code == 400
    assert resp.context["tab"] == "blocks"

    # A rubric the builder cannot load reopens in the raw editor: the saved seed stays and the
    # submitted text is kept, so saving again does not write ``[]``.
    for rubric_json in ("[", '[{"client_key": "b", "title": "B", "questions": "x"}]'):
        resp = client.post(url, data | {"rubric_json": rubric_json})
        assert resp.status_code == 400, rubric_json
        assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
        assert b"data-start-json" in resp.content
        assert html.unescape(_rubric_textarea(resp)) == "\n" + rubric_json
        if rubric_json == "[":
            assert any("Invalid JSON" in error for error in resp.context["rubric_errors"])

    # The builder keeps only the keys it models, so a failed save from the raw editor reopens
    # there with the exact text.
    payload = _valid_payload()
    payload[0]["title"] = ""
    payload[0]["note"] = "only in raw JSON"
    raw = json.dumps(payload, indent=2)
    resp = client.post(url, data | {"rubric_json": raw, "rubric_editor": "json"})
    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert html.unescape(_rubric_textarea(resp)) == "\n" + raw
    saved_only()


@pytest.mark.sweep
@pytest.mark.parametrize("rubric_json", ["{}", "[null]"])
def test_every_other_shape_the_builder_cannot_load_reopens_in_the_raw_editor(
    client, world, rubric_json
):
    tournament, league = world["tournament"], world["league"]
    config, url, data = _editor(tournament, league)
    _saved_review_block(league, config)
    login_host(client, tournament)

    resp = client.post(url, data | {"rubric_json": rubric_json})

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert html.unescape(_rubric_textarea(resp)) == "\n" + rubric_json
