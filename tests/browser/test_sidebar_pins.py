"""Pinned links come from the sidebar that the current role can open."""

from django.urls import reverse
from playwright.sync_api import expect

from core.models import UserPreference
from core.web.saved_filters import PINS


def test_pin_stage_and_unpin_after_reloading(host_page, smoke):
    """JS builds shortcuts from the current navigation and skips unavailable destinations."""
    page = host_page
    UserPreference.objects.create(
        user=smoke.host, tournament=smoke.tournament, key=PINS, value=["stage-999999"]
    )
    page.goto(reverse("tournament:dashboard", args=[smoke.tournament.slug]))
    pins = page.locator("#nav-pinned")
    page.locator(f'[aria-controls="nav-league-{smoke.league.pk}"]').click()
    label = f"{smoke.league.abbrev} · {smoke.stage.name}"
    stage = page.locator(f'#nav-leagues [data-pin-key="stage-{smoke.stage.pk}"]')
    stage.hover()
    page.get_by_role("button", name=f"Pin {label}", exact=True).click()
    expect(pins.get_by_role("link")).to_have_attribute("href", stage.get_attribute("href"))
    page.reload()
    pins.get_by_role("button", name=f"Unpin {label}").click()
    expect(pins).to_be_hidden()


def test_pinned_teams_follows_the_current_leagues(host_page, smoke):
    """The saved sport tool must survive a change to its league query string."""
    from core.tests.factories import LeagueFactory

    page = host_page
    page.goto(reverse("tournament:dashboard", args=[smoke.tournament.slug]))
    button = page.get_by_role("button", name="Pin Soccer · Teams", exact=True)
    button.hover()
    button.click()
    shortcut = page.locator("#nav-pinned a")
    expect(shortcut).to_be_visible()
    original = shortcut.get_attribute("href")
    LeagueFactory(tournament=smoke.tournament, abbrev="NEW")
    page.reload()
    updated = page.locator('.side-tool[data-pin-key="tool-soccer-Teams"]').get_attribute("href")
    assert updated != original
    expect(shortcut).to_have_attribute("href", updated)
