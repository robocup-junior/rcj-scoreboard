"""Check the print-only layout and selection on a single-badge reprint."""

from playwright.sync_api import expect

from core.tests.factories import TeamFactory


def test_reprint_only_the_checked_badge_at_the_chosen_size(host_page, smoke):
    """Use a real browser to switch print media and measure the resulting physical size."""
    team = TeamFactory(league=smoke.league, name="Comets")
    for name in ("Eva", "Jo"):
        team.contacts.create(name=name, email=f"{name}@example.test")
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/teams/?q=Comets")
    page.get_by_role("link", name="Print badges").click()
    page.get_by_label("All badges").uncheck()
    print_button = page.get_by_role("button", name="Print / Save as PDF")
    expect(print_button).to_be_disabled()
    page.get_by_role("checkbox", name="Jo", exact=False).check()
    expect(print_button).to_be_enabled()
    page.get_by_label("Height (mm)").fill("70")

    page.emulate_media(media="print")
    tag = page.locator(".name-tag:visible")
    expect(tag).to_have_count(1)
    expect(tag).to_contain_text("Jo")
    box = tag.bounding_box()
    assert abs(box["height"] * 25.4 / 96 - 70) < 0.1
