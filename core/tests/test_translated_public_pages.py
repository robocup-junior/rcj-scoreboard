"""Home, the tournament page and the error pages open in the browser's language."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import translation

from core.models import TournamentMembership
from core.tests.factories import (
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_rescue_league,
)
from core.visibility import Visibility
from documents.tests.factories import team_contact
from soccer.fixtures import generate_single_elim
from soccer.results.stage_ranking import stage_ranking
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from soccer.tests.standings_views_helpers import completed, entered_teams
from tests.helpers import GERMAN_BROWSER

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
    assert '<html lang="en">' in text


@pytest.mark.parametrize("url", ["/there-is-no-such-page/at-all/", "/t/no-such-tournament/"])
def test_a_missing_page_says_so_in_german(client, url):
    client.force_login(UserFactory())
    response = client.get(url, **GERMAN_BROWSER)
    assert response.status_code == 404
    assert "Seite nicht gefunden" in response.content.decode()


def test_a_refused_page_is_explained_in_german(client, team):
    client.force_login(UserFactory())
    url = reverse("tournament:edit", kwargs={"slug": team.league.tournament.slug})
    response = client.get(url, **GERMAN_BROWSER)
    assert response.status_code == 403
    assert '<html lang="de">' in response.content.decode()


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
        assert '<html lang="en">' in text


@pytest.fixture
def played():
    """A soccer stage with one published result, Alpha 15:3 Bravo; Charlie has not played."""
    stage = StageFactory(league__tournament=TournamentFactory(is_public=True), name="Groups")
    alpha, bravo, _charlie = entered_teams(stage, "Alpha", "Bravo", "Charlie")
    completed(stage, alpha, bravo, 15, 3)
    return stage


def _result_pages(stage):
    league = stage.league
    slug = {"slug": league.tournament.slug}
    of_league = {**slug, "abbrev": league.abbrev}
    return {
        "league": reverse("tournament:league_detail", kwargs=of_league),
        "standings": reverse("soccer:league_standings", kwargs=of_league),
        "stage": reverse("soccer:stage_standings", kwargs={**of_league, "pk": stage.pk}),
        "sport": reverse("soccer:landing", kwargs=slug),
        "display": reverse("soccer:next_matches", kwargs=slug),
    }


def test_the_results_open_in_german(client, played):
    client.force_login(team_contact(played.entries.first().team))
    texts = {
        name: client.get(url, **GERMAN_BROWSER).content.decode()
        for name, url in _result_pages(played).items()
    }
    assert all('<html lang="de">' in text for text in texts.values())
    assert "Phasen" in texts["league"]
    for name in ("standings", "stage"):
        assert "Punkte, Tordifferenz, dann direkter Vergleich" in texts[name]
        assert "zum Beispiel 15:3 zählt als 13:3" in texts[name]
        assert "Zuletzt geändert: 0\xa0Minuten her" in texts[name]
    assert "Alle Soccer-Spiele nach Tag" in texts["sport"]
    assert "Nächste Spiele" in texts["display"]


def test_a_knockout_ranking_says_in_german_how_a_place_was_reached():
    stage = StageFactory(stage_type="single_elim")
    SoccerStageConfigFactory(stage=stage, se_bracket_size=2)
    entered_teams(stage, "Alpha", "Beta")
    (final,) = generate_single_elim(stage)
    report_match(final, 3, 1)
    with translation.override("de"):
        assert [row.how for row in stage_ranking(stage)] == ["Finale gewonnen", "Finale verloren"]


def test_an_organizers_results_stay_in_english_as_a_whole(client, played):
    host = UserFactory()
    TournamentMembershipFactory(
        tournament=played.league.tournament, user=host, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    pages = _result_pages(played)
    del pages["display"]  # a screen for the hall: nothing on it is for organizers
    for url in pages.values():
        text = client.get(url, **GERMAN_BROWSER).content.decode()
        assert '<html lang="en">' in text
