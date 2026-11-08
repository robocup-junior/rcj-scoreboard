"""Tests for the Rubric tab of the document editor: one POST of the settings page saves
settings, blocks and rubric together (documents/items.py, documents/review.py).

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
    add_member,
    add_staff,
    make_rescue_league,
)
from documents.models import ReviewBlock
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    add_wide_document,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
        "hand_in": config.hand_in,
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "0",
        "scoring_bonus_points": "0",
    }
    return config, url, data


def _host(client, tournament):
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))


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


# ---------------------------------------------------------------------------
# The Rubric panel: GET seeding
# ---------------------------------------------------------------------------


def test_editor_get_seeds_the_rubric_from_existing_blocks_and_questions(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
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
    _host(client, tournament)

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


def test_editor_opens_on_the_requested_tab(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _, url, _ = _editor(tournament, league)
    _host(client, tournament)

    assert client.get(url + "?tab=rubric").context["tab"] == "rubric"
    assert client.get(url + "?tab=blocks").context["tab"] == "blocks"
    assert client.get(url + "?tab=nonsense").context["tab"] == "general"


def test_the_old_rubric_url_redirects_to_the_rubric_tab(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, _ = _editor(tournament, league)
    old = reverse(
        "documents:review_config",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "item": config.pk},
    )
    _host(client, tournament)

    resp = client.get(old)
    assert resp.status_code == 302
    assert resp["Location"] == url + "?tab=rubric"
    assert client.post(old, {"rubric_json": "[]"}).status_code == 405


# ---------------------------------------------------------------------------
# One POST saves every tab
# ---------------------------------------------------------------------------


def test_one_post_saves_settings_blocks_and_rubric(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    ReviewBlockFactory(league=league, document=config, client_key="stale", title="Stale block")
    blocks = [{"block_id": "b1", "title": "Hand-in", "questions": []}]
    _host(client, tournament)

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


def test_a_save_stays_on_the_tab_it_was_made_on(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _, url, data = _editor(tournament, league)
    _host(client, tournament)

    resp = client.post(url + "?tab=rubric", data | {"rubric_json": json.dumps(_valid_payload())})

    assert resp.status_code == 302
    assert resp["Location"] == url + "?tab=rubric"


def test_a_post_without_rubric_json_leaves_the_rubric_alone(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    ReviewBlockFactory(league=league, document=config, client_key="kept", title="Kept")
    _host(client, tournament)

    resp = client.post(url, data | {"name": "Renamed", "rubric_json": "  "})

    assert resp.status_code == 302
    config.refresh_from_db()
    assert config.name == "Renamed"
    assert ReviewBlock.objects.filter(document=config, client_key="kept").exists()


def test_an_invalid_rubric_saves_nothing_and_shows_the_posted_values(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league, name="Original")
    _saved_review_block(league, config)
    payload = _valid_payload()
    payload.append({"title": "Missing client_key", "questions": []})
    _host(client, tournament)

    resp = client.post(url, data | {"name": "Renamed", "rubric_json": json.dumps(payload)})

    assert resp.status_code == 400
    config.refresh_from_db()
    assert config.name == "Original"
    assert list(
        ReviewBlock.objects.filter(document=config).values_list("client_key", flat=True)
    ) == ["saved"]
    assert resp.context["tab"] == "rubric"
    assert any("client_key" in error for error in resp.context["rubric_errors"])
    assert resp.context["seed"] == payload
    assert resp.context["form"]["name"].value() == "Renamed"
    assert b"data-error-summary" in resp.content


def test_an_invalid_setting_saves_no_rubric_and_opens_the_general_tab(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    _host(client, tournament)

    resp = client.post(
        url, data | {"late_penalty_percent": "x", "rubric_json": json.dumps(_valid_payload())}
    )

    assert resp.status_code == 400
    assert resp.context["tab"] == "general"
    assert resp.context["seed"] == _valid_payload()
    assert not ReviewBlock.objects.filter(document=config).exists()


def test_invalid_blocks_open_the_blocks_tab(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _, url, data = _editor(tournament, league)
    _host(client, tournament)

    resp = client.post(url, data | {"blocks_json": "[{"})

    assert resp.status_code == 400
    assert resp.context["tab"] == "blocks"


def test_invalid_rubric_json_is_rejected(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    _host(client, tournament)

    resp = client.post(url, data | {"rubric_json": "{not valid json"})

    assert resp.status_code == 400
    assert any("Invalid JSON" in error for error in resp.context["rubric_errors"])
    assert not ReviewBlock.objects.filter(document=config).exists()


def _rubric_textarea(resp):
    page = resp.content.decode().split('name="rubric_json"', 1)[1]
    return page.split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]


def _saved_review_block(league, config):
    block = ReviewBlockFactory(
        league=league, document=config, client_key="saved", title="Saved block"
    )
    ReviewQuestionFactory(review_block=block, client_key="sq", title="Saved question")


@pytest.mark.parametrize(
    "rubric_json",
    ["[", "{}", "[null]", '[{"client_key": "b", "title": "B", "questions": "x"}]'],
    ids=["unparseable", "not-a-list", "null-block", "questions-not-a-list"],
)
def test_a_rubric_the_builder_cannot_load_reopens_in_the_raw_editor(client, rubric_json):
    """The saved seed stays and the submitted text reopens in the raw editor, so saving again
    does not write ``[]``."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    _saved_review_block(league, config)
    _host(client, tournament)

    resp = client.post(url, data | {"rubric_json": rubric_json})

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert b"data-start-json" in resp.content
    textarea = _rubric_textarea(resp)
    assert html.unescape(textarea) == "\n" + rubric_json


def test_a_failed_raw_editor_rubric_save_stays_in_the_raw_editor(client):
    """The builder keeps only the keys it models, so a failed save from the raw editor reopens
    there with the exact text."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    config, url, data = _editor(tournament, league)
    _saved_review_block(league, config)
    payload = _valid_payload()
    payload[0]["title"] = ""
    payload[0]["note"] = "only in raw JSON"
    raw = json.dumps(payload, indent=2)
    _host(client, tournament)

    resp = client.post(url, data | {"rubric_json": raw, "rubric_editor": "json"})

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    textarea = _rubric_textarea(resp)
    assert html.unescape(textarea) == "\n" + raw


def test_a_wide_document_has_no_rubric_tab(client):
    tournament = TournamentFactory(is_public=False)
    make_rescue_league(tournament)
    config = add_wide_document(tournament, None, "Code of conduct")
    url = reverse("documents:settings_wide", kwargs={"slug": tournament.slug, "pk": config.pk})
    _host(client, tournament)

    page = client.get(url + "?tab=rubric")
    assert page.context["tab"] == "general"
    assert "rubric_json" not in page.content.decode()


def test_rubric_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _, url, data = _editor(tournament, league)
    client.force_login(add_staff(tournament, "rescue.judge"))

    assert client.get(url).status_code == 403
    resp = client.post(url, data | {"rubric_json": json.dumps(_valid_payload())})
    assert resp.status_code == 403
    assert not ReviewBlock.objects.filter(league=league).exists()
