"""Home, the tournament page, the team list, the soccer schedule
and the results in German, on a wide and a narrow screen."""

import datetime

import pytest
from django.urls import reverse

from core.tests.factories import StageFactory
from core.visibility import Visibility
from documents.tests.factories import team_contact
from soccer.tests.factories import MatchFactory
from soccer.tests.standings_views_helpers import completed, entered_teams
from tests.browser.conftest import shot, sign_in

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("width", [1280, 390])
def test_visitors_read_home_and_the_tournament_in_german(
    browser, live_server, public_tournament, width
):
    context = browser.new_context(locale="de-DE", viewport={"width": width, "height": 900})
    page = context.new_page()
    page.goto(live_server.url)
    page.get_by_role("heading", name="RoboCupJunior-Turniere").wait_for()
    shot(page, f"german-home-{width}")
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    page.goto(live_server.url + dashboard)
    page.get_by_role("heading", name=public_tournament.name).wait_for()
    page.get_by_text("Kalender wird geladen").wait_for(state="hidden")
    assert page.locator("html").get_attribute("lang") == "de"
    # Nothing is wider than the screen.
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    shot(page, f"german-tournament-{width}")
    page.goto(live_server.url + "/no-such-page/")
    page.get_by_role("heading", name="Seite nicht gefunden").wait_for()
    context.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_a_team_contact_reads_teams_and_the_soccer_schedule_in_german(
    browser, live_server, public_tournament, width
):
    stage = StageFactory(league__tournament=public_tournament)
    kickoff = datetime.datetime(2026, 3, 3, 9, 0, tzinfo=datetime.UTC)
    for start in (kickoff, kickoff, None):
        MatchFactory(stage=stage, scheduled_start=start, visibility=Visibility.PUBLISHED)
    context = browser.new_context(locale="de-DE", viewport={"width": width, "height": 900})
    sign_in(context, live_server, team_contact(MatchFactory(stage=stage).home_team))
    page = context.new_page()
    kwargs = {"slug": public_tournament.slug}
    for name, query, count in (
        ("tournament:team_list_all", "?q=e", "Teams"),
        ("soccer:schedule", "?date=2026-03-03", "2 von 4 Spielen"),
    ):
        page.goto(live_server.url + reverse(name, kwargs=kwargs) + query)
        page.locator(".fbar-count", has_text=count).wait_for()
        assert page.locator("html").get_attribute("lang") == "de"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shot(page, f"german-{name.split(':')[1]}-{width}")
    # A filter changes the address in place; switching the language comes back to it.
    page.evaluate("history.replaceState(null, '', '?date=2026-03-04')")
    page.locator(".language-menu summary").click()
    page.locator(".language-menu button[value=en]").click()
    page.wait_for_url("**?date=2026-03-04")
    page.locator("html[lang=en]").wait_for()
    context.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_a_visitor_reads_the_results_in_german(browser, live_server, public_tournament, width):
    stage = StageFactory(league__tournament=public_tournament, name="Groups")
    alpha, bravo, charlie = entered_teams(stage, "Alpha", "Bravo", "Charlie")
    completed(stage, alpha, bravo, 15, 3)
    completed(stage, alpha, charlie, 12, 0)
    kickoff = datetime.datetime(2099, 3, 3, 9, 0, tzinfo=datetime.UTC)
    MatchFactory(stage=stage, scheduled_start=kickoff, visibility=Visibility.PUBLISHED)
    context = browser.new_context(locale="de-DE", viewport={"width": width, "height": 900})
    page = context.new_page()
    slug = {"slug": public_tournament.slug}
    league = {**slug, "abbrev": stage.league.abbrev}
    for name, kwargs, seen in (
        ("tournament:league_detail", league, "Phasen"),
        ("soccer:league_standings", league, "Reihenfolge der Teams"),
        ("soccer:landing", slug, "Alle Soccer-Spiele nach Tag"),
        ("soccer:next_matches", slug, "Nächste Spiele"),
    ):
        page.goto(live_server.url + reverse(name, kwargs=kwargs))
        page.get_by_text(seen).first.wait_for()
        assert page.locator("html").get_attribute("lang") == "de"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
        shot(page, f"german-{name.replace(':', '-')}-{width}")
    context.close()
