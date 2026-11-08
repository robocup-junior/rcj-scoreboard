"""Browser checks for W3-E2: the team portal link that exists with the team, the red person
change confirmation, New team from an empty league, and the CSV import button."""

import re

from playwright.sync_api import expect

from core.models import Team, TeamContact
from core.tests.factories import LeagueFactory, TeamFactory
from tests.browser.conftest import assert_no_console_errors


def test_every_team_has_open_copy_and_regenerate_and_no_create(host_page, smoke):
    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    page.goto(f"/t/{smoke.tournament.slug}/teams/")
    row = page.locator("tr", has_text="Wolves")
    expect(row.get_by_role("link", name=re.compile("Open team portal page"))).to_be_visible()
    expect(row.get_by_role("link", name=re.compile("Open team portal page"))).to_have_attribute(
        "target", "_blank"
    )
    expect(row.get_by_role("button", name="Copy portal link")).to_be_visible()
    expect(page.get_by_text("Create portal link")).to_have_count(0)
    old = team.portal_token
    row.locator("summary", has_text="Regenerate link").click()
    expect(row.get_by_role("alert")).to_be_visible()
    row.get_by_role("button", name="Yes, regenerate the link").click()
    page.wait_for_url(re.compile(r"/teams/\d+/edit/$|/teams/"))
    team.refresh_from_db()
    assert team.portal_token != old
    assert_no_console_errors(page)


def test_changing_the_person_asks_in_red_then_clears_the_old_details(host_page, smoke):
    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    from django.utils.timezone import now

    contact = TeamContact.objects.create(
        team=team, email="old@example.test", name="Old", phone="+436601234567", consent_at=now()
    )
    page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/teams/{team.pk}/edit/")
    page.locator('input[name="contacts-0-email"]').fill("new@example.test")
    with page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith(f"/teams/{team.pk}/edit/")
        )
    ) as first_save:
        page.locator("#team-edit-form").get_by_role("button", name="Save", exact=True).click()
    assert first_save.value.status == 400  # the required consent-reset confirmation
    confirm = page.locator("[data-clear-old-confirm]")
    expect(confirm).to_be_visible()
    expect(
        confirm.get_by_text("Clear the old person's consent, Discord handle and phone?")
    ).to_be_visible()
    confirm.get_by_role("button", name="Yes, clear them and save").click()
    page.wait_for_url(re.compile(r"/teams/$"))
    contact.refresh_from_db()
    assert contact.email == "new@example.test" and contact.phone == ""
    assert contact.consent_at is None
    # Only the deliberately exercised validation response is allowed; JS exceptions,
    # other failed resources, and later failures still fail this test/its console fixture.
    expected = "Failed to load resource: the server responded with a status of 400 (Bad Request)"
    assert page.console_errors.count(expected) <= 1
    page.console_errors[:] = [error for error in page.console_errors if error != expected]
    assert_no_console_errors(page)


def test_new_team_from_an_empty_league_and_the_csv_button(host_page, smoke):
    page = host_page
    empty = LeagueFactory(tournament=smoke.tournament, abbrev="EMP", name="Empty League")
    TeamFactory(league=smoke.league, name="Wolves")
    page.goto(f"/t/{smoke.tournament.slug}/teams/")
    panel = page.locator(".panel", has_text="Empty League")
    expect(panel.get_by_text("No teams in this league yet.")).to_be_visible()
    expect(panel.get_by_role("link", name="Import CSV")).to_be_visible()
    # the page-level picker
    page.locator("[data-new-team-picker] summary").click()
    page.locator("[data-new-team-picker]").get_by_role(
        "link", name=re.compile("EMP · Empty League")
    ).click()
    page.wait_for_url(re.compile(r"/leagues/EMP/teams/new/$"))
    page.get_by_label("Name", exact=True).fill("Foxes")
    page.get_by_role("button", name="Create team").click()
    assert Team.objects.filter(league=empty, name="Foxes").exists()
    assert_no_console_errors(page)
