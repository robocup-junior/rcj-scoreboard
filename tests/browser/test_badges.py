"""The badge preview and print layout use the same selection and physical dimensions."""

from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from tests.browser.conftest import open_picklist


def test_reprint_only_the_chosen_badge_at_the_chosen_size(host_page, smoke):
    """Use a real browser to switch print media and measure a custom badge page."""
    team = TeamFactory(league=smoke.league, name="Comets")
    for name in ("Eva", "Jo"):
        team.contacts.create(name=name, email=f"{name}@example.test")
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/teams/?q=Comets")
    page.get_by_role("link", name="Print badges").click()
    page.get_by_label("One badge per page").check()
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".name-tag:visible")).to_have_count(1)
    picker = open_picklist(page, "#badge-picker")
    picker.get_by_role("button", name="Clear").click()
    print_button = page.get_by_role("button", name="Print / Save as PDF")
    expect(print_button).to_be_disabled()
    picker.get_by_role("checkbox", name="Jo", exact=False).check()
    page.keyboard.press("Escape")
    expect(print_button).to_be_enabled()
    page.get_by_label("Width (mm)", exact=True).fill("101.6")
    page.get_by_label("Height (mm)", exact=True).fill("63.5")

    page.emulate_media(media="print")
    tag = page.locator(".name-tag:visible")
    expect(tag).to_have_count(1)
    expect(tag).to_contain_text("Jo")
    box = tag.bounding_box()
    assert abs(box["width"] * 25.4 / 96 - 101.6) < 0.1
    assert abs(box["height"] * 25.4 / 96 - 63.5) < 0.1
