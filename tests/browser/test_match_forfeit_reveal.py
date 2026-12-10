"""The match edit form shows "Forfeit side" only while the status is Forfeited."""

from django.urls import reverse
from playwright.sync_api import expect

from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def test_the_forfeit_side_shows_only_for_a_forfeit(host_page, smoke):
    match = smoke.matches[0]
    host_page.goto(
        reverse("soccer:match_edit", kwargs={"slug": smoke.tournament.slug, "number": match.number})
    )
    side = host_page.locator('[data-reveal-when="status"]')
    expect(side).to_be_hidden()
    status_picker = open_picklist(host_page, 'input[name="status"]')
    pick(status_picker, "Forfeited")
    expect(side).to_be_visible()
    expect(status_picker.locator("[data-pl-pop-btn]")).to_have_attribute("aria-expanded", "false")
    pick(status_picker, "Scheduled")
    expect(side).to_be_hidden()
