"""W3-E1: staff navigation is absent for applicants and team contacts; below committee the
sidebar keeps only the Dashboard (own entries)."""

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TeamContact, VolunteerRequest
from core.tests.factories import TeamFactory, UserFactory
from tests.helpers import make_caller


@pytest.mark.ledger("VA-01", "DW7-L28")
@pytest.mark.parametrize("role", ["applicant", "mentor", "member", "referee", "host"])
def test_ck_vol_51_sidebar_for_each_role(page, context, live_server, smoke, role):
    smoke.tournament.is_public = True
    smoke.tournament.save()
    if role in {"applicant", "mentor", "member"}:
        user = UserFactory()
        if role == "applicant":
            VolunteerRequest.objects.create(
                tournament=smoke.tournament, user=user, first_name="Ada", last_name="Applicant"
            )
        else:
            TeamContact.objects.create(
                team=TeamFactory(league=smoke.league), email=user.email, kind=role
            )
    else:
        user = make_caller(role, smoke.tournament)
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
    for name in ("Leagues", "Teams", "Fields", "Volunteer Accounts"):
        link = sidebar.get_by_role("link", name=name, exact=False)
        if role == "host":
            expect(link.first).to_be_visible()
        else:
            expect(link).to_have_count(0)
