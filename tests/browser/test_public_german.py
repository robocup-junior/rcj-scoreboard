"""Home and the tournament page in German, on a wide and a narrow screen."""

import pytest
from django.urls import reverse

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("width", [1280, 390])
def test_visitors_read_home_and_the_tournament_in_german(
    browser, live_server, public_tournament, width
):
    context = browser.new_context(locale="de-DE", viewport={"width": width, "height": 900})
    page = context.new_page()
    page.goto(live_server.url)
    page.get_by_role("heading", name="RoboCupJunior-Turniere").wait_for()
    page.screenshot(path=f"test-results/browser/german-home-{width}.png", full_page=True)
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    page.goto(live_server.url + dashboard)
    page.get_by_role("heading", name=public_tournament.name).wait_for()
    page.get_by_text("Kalender wird geladen").wait_for(state="hidden")
    assert page.locator("html").get_attribute("lang") == "de"
    # Nothing is wider than the screen.
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=f"test-results/browser/german-tournament-{width}.png", full_page=True)
    page.goto(live_server.url + "/no-such-page/")
    page.get_by_role("heading", name="Seite nicht gefunden").wait_for()
    context.close()
