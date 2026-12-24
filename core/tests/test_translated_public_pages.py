"""Home, the tournament page and the error pages open in the browser's language."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_rescue_league,
)
from core.tests.test_translated_team_pages import GERMAN_BROWSER
from core.visibility import Visibility
from documents.tests.factories import team_contact
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return TeamFactory(league=make_rescue_league(TournamentFactory(is_public=True)), name="Alpha")


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def test_home_is_german_with_one_team_and_the_visitors_links(client, team):
    client.force_login(team_contact(team))
    # A visit from within the site: Home does not send it on to the tournament.
    text = client.get(reverse("core:home"), HTTP_REFERER="http://testserver/x", **GERMAN_BROWSER)
    text = text.content.decode()
    assert '<html lang="de">' in text
    assert "Willkommen zurück" in text and "1 Team<" in text and "Teamkontakt" in text


def test_a_visitor_reads_the_tournament_page_in_german(client, team):
    response = client.get(_dashboard(team.league.tournament), **GERMAN_BROWSER)
    text = response.content.decode()
    assert '<html lang="de">' in text and "Finde Dein Team" in text
    assert "Accept-Language" in response["Vary"]


def test_an_organizers_tournament_page_stays_in_english_as_a_whole(client, team):
    tournament, host = team.league.tournament, UserFactory()
    TournamentMembershipFactory(
        tournament=tournament, user=host, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    text = client.get(_dashboard(tournament), **GERMAN_BROWSER).content.decode()
    assert '<html lang="en">' in text and "Kalender" not in text


@pytest.mark.parametrize("url", ["/there-is-no-such-page/at-all/", "/t/no-such-tournament/"])
def test_a_missing_page_says_so_in_german(client, url):
    client.force_login(UserFactory())
    response = client.get(url, **GERMAN_BROWSER)
    assert response.status_code == 404
    assert "Seite nicht gefunden" in response.content.decode()
    assert "Page not found" in client.get(url).content.decode()


def test_a_failed_security_check_is_explained_in_german():
    response = Client(enforce_csrf_checks=True).post("/", **GERMAN_BROWSER)
    assert response.status_code == 403
    assert "Sicherheitsprüfung fehlgeschlagen" in response.content.decode()


def _team_list(tournament):
    return reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})


def test_a_team_contact_reads_the_team_lists_in_german(client, team):
    client.force_login(team_contact(team))
    league = team.league
    text = client.get(_team_list(league.tournament), {"q": "Alp"}, **GERMAN_BROWSER)
    text = text.content.decode()
    assert '<html lang="de">' in text and "1 von 1 Team<" in text
    assert "Filter Name entfernen: Alp" in text
    own = reverse(
        "tournament:team_list", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    assert "Startnr." in client.get(own, **GERMAN_BROWSER).content.decode()


def test_a_visitor_reads_the_soccer_schedule_in_german(client):
    tournament = TournamentFactory(is_public=True, timezone="Europe/Berlin")
    stage = StageFactory(league__tournament=tournament)
    kickoff = datetime.datetime(2026, 3, 3, 9, 0, tzinfo=datetime.UTC)
    for start in (kickoff, None):
        MatchFactory(stage=stage, scheduled_start=start, visibility=Visibility.PUBLISHED)
    url = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    text = client.get(url, **GERMAN_BROWSER).content.decode()
    assert '<html lang="de">' in text and "Dienstag, 3. März" in text
    assert "Angesetzt" in text and "2 Spiele<" in text
    text = client.get(url, {"date": "2026-03-03"}, **GERMAN_BROWSER).content.decode()
    assert "1 von 2 Spielen" in text and "Di 3. Mär" in text
    assert '<span class="cur">Zeitplan</span>' in text


def test_an_organizers_lists_stay_in_english_as_a_whole(client, team):
    tournament, host = team.league.tournament, UserFactory()
    TournamentMembershipFactory(
        tournament=tournament, user=host, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    schedule = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    for url in (_team_list(tournament), schedule):
        text = client.get(url, **GERMAN_BROWSER).content.decode()
        assert '<html lang="en">' in text and "Filtern" not in text and "Liga" not in text
