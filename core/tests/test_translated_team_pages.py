"""Team pages, the contact form and the schedule mails' own pages open in the browser's language;
what they store stays the same in every language."""

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import translation

from core.enquiries.models import Enquiry
from core.templatetags.ui import file_size
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_rescue_league,
)
from documents.models import Submission
from documents.tests.factories import (
    REQUIRED_TEXT_QUESTION,
    DocumentFactory,
    portal_answer,
    portal_submit,
    team_contact,
    team_document_url,
)
from tests.helpers import GERMAN_BROWSER

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    tournament = TournamentFactory(is_public=True)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(
        league=team.league,
        blocks=[{"block_id": "b1", "title": "Robot", "questions": [REQUIRED_TEXT_QUESTION]}],
    )
    return team


def _page(client, url, **extra):
    response = client.get(url, **extra)
    assert response.status_code == 200
    return response.content.decode()


def _portal(team, name="home", **kwargs):
    slug = team.league.tournament.slug
    return reverse(f"portal:{name}", kwargs={"slug": slug, "team_pk": team.pk, **kwargs})


def test_the_portal_opens_in_the_browsers_language(client, team):
    client.force_login(team_contact(team))
    text = _page(client, _portal(team), **GERMAN_BROWSER)
    assert '<html lang="de">' in text and "Unterlagen" in text
    assert '<html lang="en">' in _page(client, _portal(team), HTTP_ACCEPT_LANGUAGE="fr")
    assert '<html lang="en">' in _page(client, _portal(team))


def test_a_chosen_language_beats_the_browsers(client, team):
    client.force_login(team_contact(team))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    assert '<html lang="en">' in _page(client, _portal(team), **GERMAN_BROWSER)


def test_a_document_is_answered_and_handed_in_in_german(client, team):
    client.force_login(team_contact(team))
    tournament = team.league.tournament
    document = team.league.documents.get()
    question = REQUIRED_TEXT_QUESTION["question_id"]
    page = _page(client, team_document_url(tournament, team, document), **GERMAN_BROWSER)
    # The organizers' own words stay as they wrote them.
    assert '<html lang="de">' in page and "Robot" in page and "Abgeben" in page
    client.defaults |= GERMAN_BROWSER
    submit = team_document_url(tournament, team, document, "submit")
    assert portal_submit(client, submit).status_code == 400  # the question is required
    answer = team_document_url(tournament, team, document, "answer")
    assert portal_answer(client, answer, question, "Wir").status_code == 200
    assert portal_submit(client, submit).status_code == 200
    assert Submission.objects.get().submitted_at is not None


def test_the_public_team_schedule_opens_in_the_browsers_language(client, team):
    tournament = team.league.tournament
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )
    text = _page(client, url, **GERMAN_BROWSER)
    assert '<html lang="de">' in text and "Noch keine Läufe oder Spiele angesetzt" in text


def test_the_contact_form_stores_the_same_in_german(client, team):
    tournament = team.league.tournament
    url = reverse("tournament:contact", kwargs={"slug": tournament.slug})
    page = _page(client, url, **GERMAN_BROWSER)
    assert "Etwas anderes" in page and "Something else" not in page
    answers = {"name": "Ada", "email": "a@example.org", "category": "league", "sport": ""}
    answers |= {"subject": "Hallo", "message": "Frage"}
    refused = client.post(url, answers, **GERMAN_BROWSER)
    assert refused.context["form"].errors["sport"] == ["Wähl die Liga aus."]
    answers["category"] = Enquiry.Category.GENERAL
    done = client.post(url, answers, follow=True, **GERMAN_BROWSER)
    assert "Gesendet. Wir antworten per E-Mail." in done.content.decode()
    assert Enquiry.objects.get().category == Enquiry.Category.GENERAL


def test_the_page_for_asking_is_in_german(client, team):
    client.force_login(UserFactory())
    slug = team.league.tournament.slug
    url = reverse("tournament:volunteer_ask", kwargs={"slug": slug})
    assert "Frage senden" in _page(client, url, **GERMAN_BROWSER)


@pytest.mark.parametrize(
    ("language", "size"), [("en", "1.5\xa0MB"), ("de", "1,5\xa0MB"), ("de-formal", "1,5\xa0MB")]
)
def test_file_sizes_use_the_languages_separator(language, size):
    with translation.override(language):
        assert file_size(1536 * 1024) == size
