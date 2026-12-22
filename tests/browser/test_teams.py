"""Browser checks for W3-E2: the View as team action, the red person
change confirmation, New team from an empty league, and the CSV import button."""

import re

import pytest
from playwright.sync_api import expect

from core.models import Team, TeamContact
from core.tests.factories import LeagueFactory, TeamFactory
from tests.browser.conftest import assert_no_console_errors


def test_every_team_has_a_view_as_team_action_and_no_portal_link(host_page, smoke):
    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    page.goto(f"/t/{smoke.tournament.slug}/teams/")
    row = page.locator("tr", has_text="Wolves")
    view_as = row.get_by_role("link", name=re.compile("View as team"))
    expect(view_as).to_be_visible()
    expect(view_as).to_have_attribute("target", "_blank")
    expect(row.get_by_role("button", name="Copy portal link")).to_have_count(0)
    expect(page.get_by_text("Regenerate link")).to_have_count(0)
    expect(view_as).to_have_attribute("href", re.compile(rf"/team/{team.pk}/"))
    assert_no_console_errors(page)


@pytest.mark.console_errors_ok("The server refuses the stale team edit with HTTP 409.")
def test_saving_from_the_bottom_keeps_the_conflict_in_view(host_page, smoke):
    """Wait for the server response and the page's scroll restoration after pageshow."""
    team = TeamFactory(league=smoke.league)
    page = host_page
    page.set_viewport_size({"width": 1200, "height": 520})
    page.emulate_media(reduced_motion="reduce")
    page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/teams/{team.pk}/edit/")
    page.locator('input[name="name"]').fill("My draft")
    team.name = "Their edit"
    team.save()
    page.locator('input[name="name"]').blur()
    page.keyboard.press("Control+End")
    page.wait_for_function("window.scrollY > 300")
    page.get_by_role("button", name="Save", exact=True).first.click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    page.wait_for_load_state("networkidle")
    expect(summary.locator("[data-stale-reload]")).to_be_in_viewport()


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
    page.wait_for_url(re.compile(r"/leagues/EMP/teams/new/(\?next=.*)?$"))
    page.get_by_label("Name", exact=True).fill("Foxes")
    page.get_by_role("button", name="Create team").click()
    assert Team.objects.filter(league=empty, name="Foxes").exists()
    assert_no_console_errors(page)


def test_new_team_picker_stays_on_screen_and_closes_on_escape_and_outside_click(host_page, smoke):
    page = host_page
    LeagueFactory(tournament=smoke.tournament, abbrev="TWO", name="Second League")
    for width in (320, 390, 1600):
        page.set_viewport_size({"width": width, "height": 800})
        page.goto(f"/t/{smoke.tournament.slug}/teams/")
        picker = page.locator("[data-new-team-picker]")
        picker.locator("summary").click()
        box = picker.locator(".fbar-menu-pop").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, (width, box)
        link = picker.get_by_role("link").first
        if width < 760:
            assert link.bounding_box()["height"] >= 44
        page.keyboard.press("Escape")
        expect(picker.locator(".fbar-menu-pop")).to_be_hidden()
        expect(picker.locator("summary")).to_be_focused()
        picker.locator("summary").click()
        page.get_by_role("heading", name="Teams").first.click()
        expect(picker.locator(".fbar-menu-pop")).to_be_hidden()
        picker.locator("summary").click()
        page.get_by_placeholder("Search teams").focus()  # Tab out: the focus leaves the picker
        expect(picker.locator(".fbar-menu-pop")).to_be_hidden()
    assert_no_console_errors(page)
