"""The team's document form page: outline, widgets per question type, the autosave setting, and
the scripts that save."""

import json
import re
from pathlib import Path

import pytest
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url
from tests.helpers import picked, run_node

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


@pytest.fixture
def team():
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, requirement="required")
    return team


@pytest.fixture
def contact(client, team):
    user = team_contact(team)
    client.force_login(user)
    return user


def _page(client, team):
    response = client.get(team_document_url(team.league.tournament, team))
    assert response.status_code == 200
    return response.content.decode()


def test_the_outline_has_one_entry_per_block_with_counts(client, team, contact):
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


def test_each_type_gets_its_widget(client, team, contact):
    html = _page(client, team)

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


@pytest.mark.parametrize(
    ("question", "needle"),
    [
        ({"type": "input", "max_length": 50}, 'data-placeholder="Max 50 characters"'),
        (
            {"type": "input", "max_length": 50, "hint": "What it does"},
            'data-placeholder="What it does"',
        ),
        ({"type": "url"}, 'placeholder="https://"'),
        ({"type": "url", "hint": "Link to a video"}, 'placeholder="Link to a video"'),
        # A placeholder attribute drops line breaks, so the lines are joined with a space.
        ({"type": "url", "hint": "Public link\nUnlisted"}, 'placeholder="Public link Unlisted"'),
    ],
)
def test_a_hint_is_the_placeholder_of_the_answer_field(client, team, contact, question, needle):
    config = Document.objects.get(league=team.league)
    config.blocks = [
        {
            "block_id": "b",
            "title": "B",
            "questions": [{"question_id": "q", "title": "Q", **question}],
        }
    ]
    config.save()

    assert needle in _page(client, team)


def test_the_page_carries_the_users_autosave_delay(client, team, contact):
    assert 'data-delay="5"' in _page(client, team)
    UserPreference.objects.create(
        user=contact, tournament=None, key="portal_autosave_seconds", value={"seconds": 10}
    )
    html = _page(client, team)
    assert 'data-delay="10"' in html
    assert picked(html, "autosave_delay") == "10"


def _setting_url(team):
    return reverse(
        "portal:autosave_setting",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )


@pytest.mark.parametrize("seconds", [1, 3, 5, 10])
def test_autosave_setting_stores_the_allowed_delays(client, team, contact, seconds):
    response = client.post(
        _setting_url(team), json.dumps({"seconds": seconds}), content_type="application/json"
    )

    assert response.status_code == 200 and response.json() == {"seconds": seconds}
    row = UserPreference.objects.get(user=contact, key="portal_autosave_seconds")
    assert row.value == {"seconds": seconds}


@pytest.mark.parametrize("bad", [7, 0, "5", None, True, [3]])
def test_autosave_setting_rejects_other_delays(client, team, contact, bad):
    response = client.post(
        _setting_url(team), json.dumps({"seconds": bad}), content_type="application/json"
    )

    assert response.status_code == 400
    assert not UserPreference.objects.filter(key="portal_autosave_seconds").exists()


def test_the_shipped_form_script_debounces_flushes_and_flags_conflicts():
    state = run_node(Path(__file__).parent / "js" / "portal_form.cjs")
    assert state["timers"] == [3000, 10000]
    assert state["sentBeforeTimer"] == 0
    assert state["sentAfterTimer"] == [["q1", "<p>hi</p>", "r0"]]
    assert state["flushed"] == [["q3", "unsent", ""]] and state["timerCancelled"] is True
    assert state["unchanged"] == 0
    assert state["note1Hidden"] is False and state["note2Hidden"] is True
    assert "Changed by someone else" in state["note1Text"]
    assert state["refused"] == "closed" and state["afterRefusal"] == 0
    assert state["archivedMessage"] == "The tournament is archived." and state["archivedSent"] == 1
    # Server errors and an expired session are retried, doubling the wait; a refused answer is not.
    assert state["retryWait1"] == 2000 and state["retryWait2"] == 4000 and state["sent500"] == 2
    assert state["finalState"] == "auth" and state["recovered"] == "saved"
    # A redirect to the login page (session ended) is never a save.
    assert state["expiredState"] == "auth" and state["expiredSaved"] is False
    assert state["expiredSent"] == ["tok"]
    assert state["revisionAfterRetry"] == "r0"
    assert state["rejectedSentOnce"] == 1 and state["rejectedState"] == "rejected"
    # Two quick edits never overlap; the second carries the revision the first returned.
    assert state["concurrentSends"] == 1
    assert state["chained"] == [["one", "rev-0"], ["two", "rev-1"]]


def test_the_shipped_submit_script_warns_closes_and_words_the_dialog():
    state = run_node(Path(__file__).parent / "js" / "portal_submit.cjs")
    # Warnings at 15, 10, 5 and 2 minutes by the server's clock, then the deadline.
    assert state["beforeFifteen"] == 0
    assert state["events"] == [
        ["tier", 15, 15],
        ["tier", 10, 10],
        ["tier", 5, 5],
        ["tier", 2, 2],
        ["deadline"],
    ]
    assert state["openedInside"] == [10] and state["afterwards"] == [10, 5, 2, "deadline"]
    assert state["started"] == 0 and state["stopped"] == []
    assert state["textUnsubmitted"] == (
        "15 minutes left. Only submitted answers count: press Submit before Fri 7 Nov 23:59 AoE."
    )
    assert state["textSubmitted"].endswith(
        "Your submitted version counts; changes after the deadline are not kept."
    )
    assert state["textLate"].endswith(
        "After the deadline you can still submit, marked late, with a 20% penalty."
    )
    assert state["textLateNoPenalty"].endswith("marked late.")
    # The Submit dialog: the missing list blocks Submit, else when it can still be changed.
    missing = state["missing"]
    assert missing["blocked"] is True and missing["cancel"] == "Keep editing"
    assert missing["lines"] == ["Describe your robot (Robot)", "Video"]
    assert state["ready"]["blocked"] is False and state["ready"]["action"] == "Submit"
    assert state["ready"]["body"] == [
        "Reviewers see this version once you submit.",
        "You can still change it until Mon 23 Nov 23:59 AoE.",
    ]
    assert state["ready"]["ticks"][0]["key"] == "share"
    assert state["readyChanged"]["action"] == "Submit changes"
    assert "marked late, with a 10% penalty" in state["readyAcceptLate"]["body"][1]
    assert state["readyAcceptLatePast"]["body"][1].startswith("The deadline passed on")
    assert state["readyNoDeadline"]["body"][1] == "You can change it and submit again at any time."
    # An image-only answer counts as answered, as the server judges it.
    assert state["blankWrapper"] is True and state["blankImage"] is False
    # At the deadline: read the unsaved answers first, then stop, lock, show them; once.
    assert state["closeOrder"] == ["collect", "stop", "lock", "show"]
    assert state["copied"] == [
        "Describe your robot\nFast and small\n\nVideo\nhttps://x.org",
        2,
    ]
    assert state["formatEmpty"] == ""
    # The conflict preview shows plain text, not the answer's HTML.
    assert state["previewHtml"] == "Fast & small one two"
    assert state["afterSleep"] == [10, "deadline"]
    assert state["unboundFlush"] == [["a", "typed"]]
    assert state["previewLong"] == 141 and state["previewEmpty"] == "(empty)"


@pytest.mark.parametrize(
    ("max_choices", "kind", "other", "picked"),
    [(1, "radio", "checkbox", ["b"]), (2, "checkbox", "radio", ["a", "c"])],
)
def test_a_choice_question_is_a_pick_list_that_saves_and_submits(
    client, max_choices, kind, other, picked
):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Voters")
    keys = list("abcdef")  # over five options a single pick is a pick list too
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
    document = DocumentFactory(league=team.league, name="Vote", blocks=blocks)
    client.force_login(team_contact(team))
    answer_url = team_document_url(tournament, team, document, "answer")

    def answer(value):
        body = {"question_id": "q_vote", "value": value, "base_revision": ""}
        return client.post(answer_url, json.dumps(body), content_type="application/json")

    # One pick more than the limit is refused; the script posts the list of picked keys.
    assert answer(keys[: max_choices + 1]).status_code == 400
    assert answer(picked).status_code == 200
    html = client.get(team_document_url(tournament, team, document)).content.decode()
    assert "data-picklist" in html and f'type="{other}" name="q_vote"' not in html
    shown = re.findall(rf'type="{kind}" name="q_vote" value="(\w)"[^>]*checked', html)
    assert shown == picked

    submitted = client.post(
        team_document_url(tournament, team, document, "submit"),
        json.dumps({"share": False}),
        content_type="application/json",
    )
    assert submitted.status_code == 200
    assert Submission.objects.get(team=team, document=document).answers["q_vote"] == picked
