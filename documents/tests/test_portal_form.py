"""The team's document form page: outline, widgets per question type, the autosave setting, and
the scripts that save."""

import json
import re

import pytest
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url
from tests.helpers import picked
from tests.world import module_world

pytestmark = pytest.mark.django_db

BLOCKS = [
    {
        "block_id": "b1",
        "title": "Robot",
        "questions": [
            {
                "question_id": "q_text",
                "type": "input",
                "title": "Describe your robot (100-200 words)",
                "required": True,
            },
            {"question_id": "q_url", "type": "url", "title": "Video link"},
        ],
    },
    {
        "block_id": "b2",
        "title": "Choices",
        "questions": [
            {
                "question_id": "q_few",
                "type": "choice",
                "max_choices": 1,
                "title": "Few options",
                "required": True,
                "options": [{"key": "a", "label": "Alpha"}, {"key": "b", "label": "Beta"}],
            },
            {
                "question_id": "q_many",
                "type": "choice",
                "max_choices": 1,
                "title": "Many options",
                "options": [{"key": str(n), "label": f"Option {n}"} for n in range(6)],
            },
            {
                "question_id": "q_scale",
                "type": "scale",
                "title": "Confidence",
                "scale": {"least": 1, "most": 5},
            },
        ],
    },
    {
        "block_id": "b3",
        "title": "Files",
        "questions": [
            {"question_id": "q_pdf", "type": "file", "formats": ["pdf"], "title": "Poster"},
            {"question_id": "q_note", "type": "explanationOnly", "title": "Read this first"},
        ],
    },
]


def build():
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, requirement="required")
    return team


world = module_world(build)


@pytest.fixture
def team(world):
    return world


@pytest.fixture
def contact(client, team):
    user = team_contact(team)
    client.force_login(user)
    return user


def _page(client, team):
    response = client.get(team_document_url(team.league.tournament, team))
    assert response.status_code == 200
    return response.content.decode()


def test_the_form_page_has_an_outline_a_widget_per_type_hints_and_the_autosave_setting(
    client, team, contact
):
    config = Document.objects.get(league=team.league)
    submission = Submission.objects.create(team=team, document=config)
    submission.answers = {"q_text": "<p>Fast</p>", "q_few": ["a"]}
    submission.save()

    html = _page(client, team)

    outline = html[html.index("data-outline") : html.index("portal-sections-select")]
    entries = re.findall(
        r'data-outline-item="(\w+)".*?class="portal-outline-name">(.*?)</span>', outline, re.S
    )
    assert entries == [("b1", "Robot"), ("b2", "Choices"), ("b3", "Files")]
    # Counts are answered/total of the questions (the explanation text is not one).
    assert re.findall(r"data-count>(\d+/\d+)<", outline) == ["1/2", "1/3", "0/1"]
    # Robot has its required answer, Choices its one: ticked; Files has nothing.
    assert outline.count("is-complete") == 2

    assert 'data-toolbar="light"' in html
    assert "data-word-count" in html and 'data-min="100"' in html and 'data-max="200"' in html
    assert 'type="url"' in html and "data-open-link" in html
    assert 'for="q-q_url"' in html and 'id="q-q_url"' in html  # the label is tied to its input
    # Pick one of up to five options: buttons; more: the pick list.
    few = html[html.index('data-question-id="q_few"') : html.index('data-question-id="q_many"')]
    assert "portal-chip" in few and "<select" not in few
    many = html[html.index('data-question-id="q_many"') : html.index('data-question-id="q_scale"')]
    assert 'data-widget="picker"' in many and "portal-chip" not in many
    scale = html[html.index('data-question-id="q_scale"') : html.index('data-question-id="q_pdf"')]
    assert scale.count("portal-chip") >= 5
    # File question: choose, then an explicit Upload button; no Replace/Remove before a file.
    assert 'data-act="upload"' in html and "data-file-input" in html
    assert 'accept=".pdf"' in html
    assert "Read this first" in html
    # Submit is live on an editable page; its pop-up is portal_submit.js.
    assert re.search(r"data-submit-button>", html)

    for question, needle in (
        ({"type": "input", "max_length": 50}, 'data-placeholder="Max 50 characters"'),
        (
            {"type": "input", "max_length": 50, "hint": "What it does"},
            'data-placeholder="What it does"',
        ),
        ({"type": "url"}, 'placeholder="https://"'),
        ({"type": "url", "hint": "Link to a video"}, 'placeholder="Link to a video"'),
        # A placeholder attribute drops line breaks, so the lines are joined with a space.
        ({"type": "url", "hint": "Public link\nUnlisted"}, 'placeholder="Public link Unlisted"'),
    ):
        config.blocks = [
            {
                "block_id": "b",
                "title": "B",
                "questions": [{"question_id": "q", "title": "Q", **question}],
            }
        ]
        config.save()
        assert needle in _page(client, team), needle

    assert 'data-delay="5"' in _page(client, team)
    for seconds in (1, 3, 5, 10):
        response = client.post(
            _setting_url(team), json.dumps({"seconds": seconds}), content_type="application/json"
        )
        assert response.status_code == 200 and response.json() == {"seconds": seconds}
        row = UserPreference.objects.get(user=contact, key="portal_autosave_seconds")
        assert row.value == {"seconds": seconds}
    html = _page(client, team)
    assert 'data-delay="10"' in html
    assert picked(html, "autosave_delay") == "10"
    for bad in (7, 0, "5", None, True, [3]):
        response = client.post(
            _setting_url(team), json.dumps({"seconds": bad}), content_type="application/json"
        )
        assert response.status_code == 400, bad
    row = UserPreference.objects.get(user=contact, key="portal_autosave_seconds")
    assert row.value == {"seconds": 10}, "a refused delay stores nothing"


def _setting_url(team):
    return reverse(
        "portal:autosave_setting",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )


def test_a_choice_question_is_a_pick_list_that_saves_and_submits(client, team, contact):
    tournament = team.league.tournament
    keys = list("abcdef")  # over five options a single pick is a pick list too
    for max_choices, kind, other, picked_keys in (
        (1, "radio", "checkbox", ["b"]),
        (2, "checkbox", "radio", ["a", "c"]),
    ):
        blocks = [
            {
                "block_id": "b1",
                "title": "Vote",
                "questions": [
                    {
                        "question_id": "q_vote",
                        "type": "choice",
                        "title": "Best team",
                        "required": True,
                        "max_choices": max_choices,
                        "options": [{"key": k, "label": k.upper()} for k in keys],
                    }
                ],
            }
        ]
        document = DocumentFactory(league=team.league, name=f"Vote {max_choices}", blocks=blocks)
        answer_url = team_document_url(tournament, team, document, "answer")

        def answer(value, url=answer_url):
            body = {"question_id": "q_vote", "value": value, "base_revision": ""}
            return client.post(url, json.dumps(body), content_type="application/json")

        # One pick more than the limit is refused; the script posts the list of picked keys.
        assert answer(keys[: max_choices + 1]).status_code == 400
        assert answer(picked_keys).status_code == 200
        html = client.get(team_document_url(tournament, team, document)).content.decode()
        assert "data-picklist" in html and f'type="{other}" name="q_vote"' not in html
        shown = re.findall(rf'type="{kind}" name="q_vote" value="(\w)"[^>]*checked', html)
        assert shown == picked_keys

        submitted = client.post(
            team_document_url(tournament, team, document, "submit"),
            json.dumps({"share": False}),
            content_type="application/json",
        )
        assert submitted.status_code == 200
        assert Submission.objects.get(team=team, document=document).answers["q_vote"] == picked_keys
