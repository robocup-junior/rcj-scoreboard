"""W3-E1: staff navigation is absent for applicants and team contacts; below committee the
sidebar keeps only the Dashboard (own entries)."""

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.tests.factories import UserFactory, make_applicant


@pytest.mark.ledger("VA-01", "DW7-L28")
def test_ck_vol_51_sidebar_for_each_role(page, context, live_server, smoke):
    """An applicant sees only the Dashboard; the other roles are in test_volunteer_accounts_e1."""
    smoke.tournament.is_public = True
    smoke.tournament.save()
    user = UserFactory()
    make_applicant(tournament=smoke.tournament, user=user, first_name="Ada", last_name="Applicant")
    client = Client()
    client.force_login(user)
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    page.goto(f"/t/{smoke.tournament.slug}/")
    sidebar = page.get_by_role("complementary", name="Primary navigation")
    expect(sidebar.get_by_role("link", name="Dashboard", exact=False).first).to_be_visible()
    for name in ("Leagues", "Teams", "Fields", "People"):
        expect(sidebar.get_by_role("link", name=name, exact=False)).to_have_count(0)
