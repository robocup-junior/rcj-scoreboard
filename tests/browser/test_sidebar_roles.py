"""W3-E1: staff navigation is absent for applicants and team contacts; below committee the
sidebar keeps only the Dashboard (own entries)."""

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import tournament_tz
from core.tests.factories import UserFactory, make_applicant


@pytest.mark.ledger("VA-01", "DW7-L28")
def test_ck_vol_51_sidebar_for_each_role_and_live_setup_folds_by_choice(
    host_page, live_server, smoke
):
    """An applicant sees only the Dashboard (the other roles are in test_volunteer_accounts_e1);
    for the host the browser remembers section choices and reveals the current nested link."""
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
