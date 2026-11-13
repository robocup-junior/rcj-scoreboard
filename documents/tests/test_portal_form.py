"""The team's document form page: outline, widgets per question type, the autosave setting, and
the scripts that save."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url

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
                "type": "select",
                "title": "Few options",
                "required": True,
                "options": [{"key": "a", "label": "Alpha"}, {"key": "b", "label": "Beta"}],
            },
            {
                "question_id": "q_many",
                "type": "select",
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
            {"question_id": "q_pdf", "type": "pdf", "title": "Poster"},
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
    submission.answers = {"q_text": "<p>Fast</p>", "q_few": "a"}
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
    # Up to five options: buttons; more: a dropdown.
    few = html[html.index('data-question-id="q_few"') : html.index('data-question-id="q_many"')]
    assert "portal-chip" in few and "<select" not in few
    many = html[html.index('data-question-id="q_many"') : html.index('data-question-id="q_scale"')]
    assert 'data-widget="dropdown"' in many and "portal-chip" not in many
    scale = html[html.index('data-question-id="q_scale"') : html.index('data-question-id="q_pdf"')]
    assert scale.count("portal-chip") >= 5
    # File question: choose, then an explicit Upload button; no Replace/Remove before a file.
    assert 'data-act="upload"' in html and "data-file-input" in html
    assert 'accept=".pdf"' in html
    assert "Read this first" in html
    # The Submit placeholder is there and disabled (the pop-up is a later step).
    assert re.search(r"data-submit-button disabled", html)


def test_the_page_carries_the_users_autosave_delay(client, team, contact):
    assert 'data-delay="5"' in _page(client, team)
    UserPreference.objects.create(
        user=contact, tournament=None, key="portal_autosave_seconds", value={"seconds": 10}
    )
    html = _page(client, team)
    assert 'data-delay="10"' in html
    assert '<option value="10" selected>' in html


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


def test_the_light_toolbar_is_the_reduced_one():
    source = (Path(settings.BASE_DIR) / "static/js/rich_text_editor.js").read_text(encoding="utf8")
    light = source[source.index("var LIGHT_TOOLBAR") : source.index("var MAX_EDGE")]
    for wanted in ('"bold"', '"italic"', 'list: "ordered"', 'list: "bullet"', '"link"'):
        assert wanted in light
    for unwanted in ("header", "color", "font", "align", "script", "code-block"):
        assert unwanted not in light


def test_the_shipped_form_script_debounces_flushes_and_flags_conflicts():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js" / "portal_form.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    state = json.loads(result.stdout)
    assert state["timers"] == [3000, 10000]
    assert state["sentBeforeTimer"] == 0
    assert state["sentAfterTimer"] == [["q1", "<p>hi</p>", "r0"]]
    assert state["flushed"] == [["q3", "unsent", ""]] and state["timerCancelled"] is True
    assert state["unchanged"] == 0
    assert state["note1Hidden"] is False and state["note2Hidden"] is True
    assert "Changed by someone else" in state["note1Text"]
    assert state["refused"] == "closed" and state["afterRefusal"] == 0
    # Server errors and an expired session are retried, doubling the wait; a refused answer is not.
    assert state["retryWait1"] == 2000 and state["retryWait2"] == 4000 and state["sent500"] == 2
    assert state["finalState"] == "auth" and state["recovered"] == "saved"
    assert state["revisionAfterRetry"] == "r0"
    assert state["rejectedSentOnce"] == 1 and state["rejectedState"] == "rejected"
    # Two quick edits never overlap; the second carries the revision the first returned.
    assert state["concurrentSends"] == 1
    assert state["chained"] == [["one", "rev-0"], ["two", "rev-1"]]
