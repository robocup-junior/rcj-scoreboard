"""Browser checks for W3-E2: the red person change confirmation, the new-team picker's placement,
the View as team action and a stale team edit that stays in view."""

import re

import pytest
from django.utils.timezone import now
from playwright.sync_api import expect

from core.models import TeamContact
from core.tests.factories import LeagueFactory, TeamFactory
from tests.browser.conftest import assert_no_console_errors


@pytest.mark.console_errors_ok("The server refuses the stale team edit with HTTP 409.")
def test_changing_the_person_asks_in_red_a_stale_save_stays_in_view_and_the_new_team_picker_fits(
    host_page, smoke
):
    page = host_page
    LeagueFactory(tournament=smoke.tournament, abbrev="TWO", name="Second League")
    team = TeamFactory(league=smoke.league, name="Wolves")
    contact = TeamContact.objects.create(
        team=team, email="old@example.test", name="Old", phone="+436601234567", consent_at=now()
    )
    edit = f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/teams/{team.pk}/edit/"
    # Stage 1: changing the person asks in red, then clears the old details.
    page.goto(edit)
    page.locator('input[name="contacts-0-email"]').fill("new@example.test")
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith(edit)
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

    # Stage 2: the new-team picker stays on screen at each width and closes on Escape, on an
    # outside click and when the focus leaves it (the layout follows a resize: no reload).
    page.goto(f"/t/{smoke.tournament.slug}/teams/")
    # Stage 2a: every team has a View as team action and no portal link.
    row = page.locator("tr", has_text="Wolves")
    view_as = row.get_by_role("link", name=re.compile("View as team"))
    expect(view_as).to_be_visible()
    expect(view_as).to_have_attribute("target", "_blank")
    expect(view_as).to_have_attribute("href", re.compile(rf"/team/{team.pk}/"))
    expect(row.get_by_role("button", name="Copy portal link")).to_have_count(0)
    expect(page.get_by_text("Regenerate link")).to_have_count(0)

    picker = page.locator("[data-new-team-picker]")
    for width in (320, 1600):
        page.set_viewport_size({"width": width, "height": 800})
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

    # Stage 3: saving from the bottom keeps the conflict in view. Wait for the server response
    # and the page's scroll restoration after pageshow.
    page.set_viewport_size({"width": 1200, "height": 520})
    page.emulate_media(reduced_motion="reduce")
    page.goto(edit)
    page.locator('input[name="name"]').fill("My draft")
    team.refresh_from_db()
    team.name = "Their edit"
    team.save()
    page.locator('input[name="name"]').blur()
    page.keyboard.press("Control+End")
    page.wait_for_function("window.scrollY > 300")
    page.get_by_role("button", name="Save", exact=True).first.click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    # Scroll restoration runs after the load and a frame: wait for those, then look.
    page.wait_for_load_state("load")
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(summary.locator("[data-stale-reload]")).to_be_in_viewport()
