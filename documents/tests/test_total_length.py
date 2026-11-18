"""A document's ``max_length`` limits all its written answers together (#291); a question's own
``max_length`` still limits that one answer. Blank means no limit."""

import json

import pytest

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url

pytestmark = pytest.mark.django_db

BLOCKS = [
    {
        "block_id": "b1",
        "title": "Robot",
        "questions": [
            {"question_id": "q_a", "type": "input", "title": "Robot", "max_length": 30},
            {"question_id": "q_b", "type": "input", "title": "Team"},
            {"question_id": "q_url", "type": "url", "title": "Video link"},
        ],
    },
]


@pytest.fixture
def team(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, max_length=50)
    client.force_login(team_contact(team))
    return team


def _post(client, team, name, payload):
    url = team_document_url(team.league.tournament, team, None, name)
    return client.post(url, json.dumps(payload), content_type="application/json")


def _save(client, team, question_id, value):
    return _post(client, team, "answer", {"question_id": question_id, "value": value})


def _answers(team):
    return Submission.objects.get(team=team).answers


def _set_limit(team, limit):
    document = Document.objects.get(league=team.league)
    document.max_length = limit
    document.save(update_fields=["max_length"])


def test_the_written_answers_together_stay_within_the_document_limit(client, team):
    assert _save(client, team, "q_a", "<p>" + "a" * 30 + "</p>").status_code == 200
    # Markup is not counted: 20 visible characters (an entity is one) fill the limit of 50.
    assert _save(client, team, "q_b", "<p>" + "b" * 19 + "&amp;</p>").status_code == 200
    kept = _answers(team)["q_b"]

    response = _save(client, team, "q_b", "b" * 21)

    assert response.status_code == 400
    assert "at most 50 characters" in response.json()["error"]
    assert _answers(team)["q_b"] == kept
    # A link is not a written answer and does not count.
    assert _save(client, team, "q_url", "https://example.org/" + "v" * 40).status_code == 200


def test_a_question_keeps_its_own_limit_and_a_blank_document_limit_is_none(client, team):
    assert _save(client, team, "q_a", "a" * 31).status_code == 400
    _set_limit(team, None)
    assert _save(client, team, "q_a", "a" * 31).status_code == 400
    assert _save(client, team, "q_b", "b" * 500).status_code == 200


def test_over_a_limit_set_later_answers_can_shrink_but_not_submit(client, team):
    _set_limit(team, None)
    _save(client, team, "q_a", "a" * 30)
    _save(client, team, "q_b", "b" * 40)
    _set_limit(team, 50)

    assert _save(client, team, "q_b", "b" * 41).status_code == 400
    assert _save(client, team, "q_b", "b" * 35).status_code == 200
    response = _post(client, team, "submit", {})

    assert response.status_code == 400
    assert "it has 65" in response.json()["error"]
    assert Submission.objects.get(team=team).submitted_at is None


def test_the_portal_shows_the_limit_and_the_running_total(client, team):
    _save(client, team, "q_a", "<p>Fast</p>")
    url = team_document_url(team.league.tournament, team, None, "document")

    page = client.get(url).content.decode()

    assert "at most 50 characters together" in page
    assert 'data-total-count data-max="50"><span data-chars>4</span> of 50 characters' in page
