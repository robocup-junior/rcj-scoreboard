"""W3-E1: staff navigation is absent for applicants and team contacts; below committee the
sidebar keeps only the Dashboard (own entries)."""

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import UserPreference, tournament_tz
from core.tests.factories import LeagueFactory, UserFactory, make_applicant
from core.web.saved_filters import PINS


@pytest.mark.ledger("VA-01", "DW7-L28")
def test_ck_vol_51_sidebar_for_each_role_live_setup_folds_and_pinned_links(
    host_page, live_server, smoke
):
    """An applicant sees only the Dashboard (the other roles are in test_volunteer_accounts_e1);
    for the host the browser remembers section choices, reveals the current nested link and builds the
    pinned links."""
    tournament = smoke.tournament
    tournament.is_public = True
    tournament.start_date = tournament.end_date = timezone.localdate(
        timezone=tournament_tz(tournament)
    )
    tournament.save()
    user = UserFactory()
    make_applicant(tournament=tournament, user=user, first_name="Ada", last_name="Applicant")
    make_applicant(tournament=tournament, leagues=[smoke.league])

    # Applicant: only the Dashboard, in a context of their own.
    client = Client()
    client.force_login(user)
    applicant = host_page.context.browser.new_context(base_url=live_server.url)
    applicant.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    other = applicant.new_page()
    other.goto(f"/t/{tournament.slug}/")
    sidebar = other.get_by_role("complementary", name="Primary navigation")
    expect(sidebar.get_by_role("link", name="Dashboard", exact=False).first).to_be_visible()
    for name in ("Leagues", "Teams", "Fields", "People"):
        expect(sidebar.get_by_role("link", name=name, exact=False)).to_have_count(0)
    applicant.close()

    # Host: live setup only folds by choice and keeps messages accessible.
    slug = {"slug": tournament.slug}
    host_page.goto(reverse("tournament:dashboard", kwargs=slug))
    toggle = host_page.locator('[aria-controls="nav-setup"]')
    setup = host_page.locator("#nav-setup")
    expect(setup).to_be_visible()
    toggle.click()
    host_page.reload()
    expect(setup).to_be_hidden()
    expect(toggle.locator(".side-badge")).to_be_visible()

    host_page.locator('[aria-controls="side-mail-group"]').click()
    host_page.locator('[aria-controls="nav-quick"]').click()
    host_page.goto(reverse("tournament:mail_outgoing", kwargs=slug))
    expect(host_page.locator("#side-mail-group a.active")).to_be_visible()
    expect(setup).to_be_hidden()

    # Pinned links: JS builds shortcuts from the current navigation and skips unavailable
    # destinations; the saved sport tool survives a change to its league query string.
    page = host_page
    UserPreference.objects.create(
        user=smoke.host, tournament=tournament, key=PINS, value=["stage-999999"]
    )
    page.goto(reverse("tournament:dashboard", kwargs=slug))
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

    # The pinned Teams tool follows the current leagues.
    button = page.get_by_role("button", name="Pin Soccer · Teams", exact=True)
    button.hover()
    button.click()
    shortcut = page.locator("#nav-pinned a")
    expect(shortcut).to_be_visible()
    original = shortcut.get_attribute("href")
    LeagueFactory(tournament=tournament, abbrev="NEW")
    page.reload()
    updated = page.locator('.side-tool[data-pin-key="tool-soccer-Teams"]').get_attribute("href")
    assert updated != original
    expect(shortcut).to_have_attribute("href", updated)
