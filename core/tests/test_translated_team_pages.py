"""Team pages, the contact form and the schedule mails' own pages open in the browser's language;
what they store stays the same in every language."""

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import translation

from core.enquiries.models import Enquiry
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_rescue_league,
)
from core.tests.volunteer_form_helpers import volunteer_url
from documents.models import Submission
from documents.templatetags.document_tags import file_size
from documents.tests.factories import (
    REQUIRED_TEXT_QUESTION,
    DocumentFactory,
    team_contact,
    team_document_url,
)

pytestmark = pytest.mark.django_db

GERMAN_BROWSER = {"HTTP_ACCEPT_LANGUAGE": "de-DE,de;q=0.9,en;q=0.5"}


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


@pytest.mark.parametrize("page", ["home", "documents", "files"])
def test_the_portal_opens_in_the_browsers_language(client, team, page):
    client.force_login(team_contact(team))
    text = _page(client, _portal(team, page), **GERMAN_BROWSER)
    assert '<html lang="de">' in text and "Unterlagen" in text
    assert '<html lang="en">' in _page(client, _portal(team, page), HTTP_ACCEPT_LANGUAGE="fr")
    assert '<html lang="en">' in _page(client, _portal(team, page))


def test_a_chosen_language_beats_the_browsers(client, team):
    contact = team_contact(team)
    client.force_login(contact)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    assert '<html lang="en">' in _page(client, _portal(team), **GERMAN_BROWSER)
    contact.language = "de-formal"
    contact.save(update_fields=["language"])
    assert "Ihr" in _page(client, _portal(team), **GERMAN_BROWSER)


def test_the_volunteer_form_still_only_offers_the_browsers_language(client, team):
    client.force_login(UserFactory())
    url = volunteer_url(team.league.tournament)
    assert '<html lang="en">' in _page(client, url, **GERMAN_BROWSER)


def test_a_document_is_answered_and_handed_in_in_german(client, team):
    client.force_login(team_contact(team))
    tournament = team.league.tournament
    document = team.league.documents.get()
    question = REQUIRED_TEXT_QUESTION["question_id"]
    page = _page(client, team_document_url(tournament, team, document), **GERMAN_BROWSER)
    # The organizers' own words stay as they wrote them.
    assert "Robot" in page and "Abgeben" in page
    submit = team_document_url(tournament, team, document, "submit")
    refused = client.post(submit, {f"q_{question}": ""}, **GERMAN_BROWSER)
    assert "Submission" not in refused.content.decode()
    assert not Submission.objects.filter(submitted_at__isnull=False).exists()


def test_the_public_team_schedule_opens_in_the_browsers_language(client, team):
    tournament = team.league.tournament
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )
    text = _page(client, url, **GERMAN_BROWSER)
    assert '<html lang="de">' in text and "Noch keine Läufe oder Spiele angesetzt" in text
    assert "No runs or matches scheduled yet" in _page(client, url)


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
