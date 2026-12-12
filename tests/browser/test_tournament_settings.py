"""Browser checks for tournament settings and the soccer award scoring settings."""

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def _source(page):
    return open_picklist(page, 'input[name="people_source"]')


def test_the_slot_manager_season_opens_with_slot_manager_and_keeps_its_value(host_page, smoke):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    season = host_page.locator("#slot-manager-season-field")
    field = host_page.get_by_label("Slot manager season")
    expect(season).to_be_hidden()

    pick(_source(host_page), "Slot manager")
    expect(season).to_be_visible()
    slot_manager = host_page.locator('input[name="people_source"][value="slot_manager"]')
    expect(slot_manager).to_have_attribute("aria-controls", "slot-manager-season-field")
    field.fill("2027")

    pick(_source(host_page), "Entered here")
    expect(season).to_be_hidden()
    pick(_source(host_page), "Slot manager")
    expect(field).to_have_value("2027")


@pytest.mark.console_errors_ok("a failed save answers 400 by design")
def test_a_wrong_season_comes_back_open_with_its_error(host_page, smoke):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    pick(_source(host_page), "Slot manager")
    host_page.get_by_label("Slot manager season").fill("1999")
    host_page.get_by_role("button", name="Save").click()
    expect(host_page.get_by_role("alert").filter(has_text="Not saved")).to_be_visible()
    expect(host_page.locator("#slot-manager-season-field")).to_be_visible()
    expect(host_page.locator("#slot-manager-season-field .invalid-feedback")).to_be_visible()


def test_table_one_keeps_an_edit_typed_while_saving(host_page, smoke):
    """Wait for the 500 ms autosave after releasing the first settings response."""
    from django.urls import reverse

    page = host_page
    path = reverse("soccer:ranking_matches", kwargs={"slug": smoke.tournament.slug})
    page.goto(path)
    # Hold the first reply until the host has typed a second value.
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = (url, options) => {
            const response = send(url, options);
            if (options?.method !== "POST") return response;
            window.fetch = send;
            return new Promise(resolve => { window.release = () => resolve(response); });
        };
    }""")
    base = page.locator("#rank-base")

    def saving(response):
        return response.request.method == "POST" and response.url.endswith(path)

    base.fill("44")
    with page.expect_response(saving):
        base.blur()
    base.fill("55")
    with page.expect_response(saving, timeout=5000) as saved:
        page.evaluate("window.release()")
    assert saved.value.ok
    page.goto(path)
    expect(base).to_have_value("55")
