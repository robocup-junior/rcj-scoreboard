"""Team pages open in the browser's language."""

import pytest
from django.conf import settings
from django.urls import reverse

from core.tests.factories import TeamFactory, make_rescue_league
from documents.tests.factories import team_contact

pytestmark = pytest.mark.django_db

GERMAN_BROWSER = {"HTTP_ACCEPT_LANGUAGE": "de-DE,de;q=0.9,en;q=0.5"}


@pytest.fixture
def team(public_tournament):
    return TeamFactory(league=make_rescue_league(public_tournament), name="Alpha")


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
    assert '<html lang="de">' in text and "language-offer" not in text
    assert '<html lang="en">' in _page(client, _portal(team), HTTP_ACCEPT_LANGUAGE="fr")
    assert '<html lang="en">' in _page(client, _portal(team))


def test_a_chosen_language_beats_the_browsers(client, team):
    client.force_login(team_contact(team))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    assert '<html lang="en">' in _page(client, _portal(team), **GERMAN_BROWSER)
