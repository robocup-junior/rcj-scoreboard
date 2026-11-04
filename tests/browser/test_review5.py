"""Browser checks for the step 5 review fixes (V5-13); run via scripts/browser-tests.sh."""

from playwright.sync_api import expect


def test_date_picker_keeps_keyboard_focus_after_a_press(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/edit/")
    grid = page.locator(".date-range-grid")
    first = grid.locator("button[data-key]").nth(3)
    key = first.get_attribute("data-key")
    first.focus()
    page.keyboard.press("Enter")
    expect(page.locator(f'.date-range-grid button[data-key="{key}"]')).to_be_focused()
    # A second press on a later day works without tabbing back into the grid.
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    assert page.locator(".date-range-grid button.e").count() == 1
