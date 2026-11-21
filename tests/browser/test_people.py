"""People: a new account applies with the volunteer form and gets a role's permissions on
approval; decisions on Volunteer applications and non-Soccer joining (W3-E1)."""

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.join_links import ensure_default_join_links
from core.models import JoinLink
from core.models_people import Person
from core.people import permission_role
from core.tests.factories import LeagueFactory, UserFactory, make_applicant


def _sign_in(context, live_server, user):
    """Swap the browser's session for ``user``'s (no e-mail round trip)."""
    client = Client()
    client.force_login(user)
    context.clear_cookies()
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )


def test_a_new_account_applies_and_the_approved_roles_permission_shows_in_the_sidebar(
    page, context, live_server, smoke
):
    tournament = smoke.tournament
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save()
    tournament.default_roles.clear()  # the picker then starts from the wish alone
    scorekeeper = permission_role(tournament, "soccer.scorekeeper")
    applicant = UserFactory()
    home = f"/t/{tournament.slug}/"
    sidebar = page.get_by_role("complementary", name="Primary navigation")

    _sign_in(context, live_server, applicant)
    page.goto(home)
    expect(sidebar.get_by_role("link", name="Enter results")).to_have_count(0)
    response = page.goto(reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug}))
    assert response.status == 200
    page.get_by_label("First name", exact=True).fill("Vera")
    page.get_by_label("Last name", exact=True).fill("Newcomer")
    page.get_by_label("First wish", exact=True).select_option(label=scorekeeper.label)
    page.get_by_label("Languages", exact=True).fill("English")
    page.get_by_role("button", name="Send request", exact=True).click()
    expect(page.get_by_text("pending", exact=True)).to_be_visible()
    person = Person.objects.get(tournament=tournament, user=applicant)
    assert person.status == Person.Status.APPLIED

    _sign_in(context, live_server, smoke.host)
    page.goto(reverse("tournament:applications", kwargs={"slug": tournament.slug}))
    row = page.get_by_role("row").filter(has_text="Vera Newcomer")
    expect(row).to_have_count(1)
    tick = row.get_by_label(scorekeeper.label, exact=True)
    expect(tick).not_to_be_checked()  # a wished permission role is never pre-ticked
    tick.check()
    row.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Nobody is waiting for approval.")).to_be_visible()
    person.refresh_from_db()
    assert person.status == Person.Status.APPROVED
    assert person.assignments.filter(role=scorekeeper).exists()

    _sign_in(context, live_server, applicant)
    page.goto(home)
    expect(sidebar.get_by_role("link", name="Enter results").first).to_be_visible()


@pytest.mark.ledger("VA-02", "WORD-1", "FU2-Q1", "FU2-Q2")
def test_ck_vol_52_approve_on_applications_and_count_drops(host_page, smoke):
    request = make_applicant(
        tournament=smoke.tournament, first_name="Mia", last_name="Applicant", referee=False
    )
    page = host_page
    slug = {"slug": smoke.tournament.slug}
    response = page.goto(reverse("tournament:join_links", kwargs=slug))
    assert response.status == 200
    expect(page.get_by_label("Show the join links to members", exact=True)).to_be_visible()
    expect(page.locator('[data-join-settings] input[type="checkbox"]')).to_have_count(4)
    response = page.goto(reverse("tournament:applications", kwargs=slug))
    assert response.status == 200
    expect(page.locator('[title="Waiting for approval (1)"]')).to_be_visible()
    row = page.get_by_role("row").filter(has_text="Mia Applicant")
    expect(row).to_have_count(1)
    row.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Nobody is waiting for approval.")).to_be_visible()
    expect(page.locator('[title="Waiting for approval (1)"]')).to_have_count(0)
    request.refresh_from_db()
    assert request.status == "approved"


@pytest.mark.ledger("VA-04")
@pytest.mark.parametrize("sport", ["rescue", "onstage"])
def test_ck_vol_54_non_soccer_link_does_not_make_a_referee(host_page, smoke, sport):
    LeagueFactory(tournament=smoke.tournament, abbrev=sport.upper(), league_type=sport)
    ensure_default_join_links(smoke.tournament)
    label = "Rescue volunteers" if sport == "rescue" else "OnStage volunteers"
    link = JoinLink.objects.get(tournament=smoke.tournament, label=label)
    page = host_page
    page.goto(f"/join/{link.code}/")
    expect(page.get_by_text("Can referee", exact=True)).to_have_count(0)
    page.get_by_label("First name", exact=True).fill("Nora")
    page.get_by_label("Last name", exact=True).fill("Volunteer")
    page.get_by_role(
        "button", name="Join" if link.approves_at_once else "Send request", exact=True
    ).click()
    if link.approves_at_once:
        expect(page.get_by_text("You joined", exact=False).first).to_be_visible()
    else:
        expect(page.get_by_text("Your request", exact=False).first).to_be_visible()
    assert not smoke.tournament.referees.filter(person__user=smoke.host).exists()
    assert (
        Person.objects.get(user=smoke.host, tournament=smoke.tournament).offers_to_referee is False
    )


@pytest.mark.ledger("VA-03")
def test_ck_vol_53_request_button_hidden_for_permissions(host_page, smoke):
    smoke.tournament.is_public = True
    smoke.tournament.accept_volunteer_requests = True
    smoke.tournament.save()
    host_page.goto(f"/t/{smoke.tournament.slug}/")
    expect(host_page.get_by_role("link", name="Request to volunteer", exact=True)).to_have_count(0)
