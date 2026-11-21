"""W3-E1: decisions on Volunteer Accounts and non-Soccer joining."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.join_links import ensure_default_join_links
from core.models import JoinLink
from core.models_people import Person
from core.tests.factories import LeagueFactory, make_applicant


@pytest.mark.ledger("VA-02", "WORD-1", "FU2-Q1", "FU2-Q2")
def test_ck_vol_52_approve_on_accounts_and_count_drops(host_page, smoke):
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
    panel = page.locator("#waiting-for-approval")
    expect(panel).to_contain_text("Waiting for approval (1)")
    panel.get_by_role("button", name="Approve", exact=True).click()
    expect(page.locator("#waiting-for-approval")).to_have_count(0)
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
