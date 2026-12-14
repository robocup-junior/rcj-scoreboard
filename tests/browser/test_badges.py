"""The badge preview posts the picked badges to the server; the PDF it returns is the preview."""

from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from tests.browser.conftest import open_picklist


def test_the_picks_and_the_size_go_to_the_pdf(host_page, smoke):
    team = TeamFactory(league=smoke.league, name="Comets")
    for name in ("Eva", "Jo"):
        team.contacts.create(name=name, email=f"{name}@example.test")
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/teams/?q=Comets")
    page.get_by_role("link", name="Print badges").click()
    count = page.locator("#badge-count")
    expect(count).to_have_text("2 of 2 selected")

    picker = open_picklist(page, "#badge-picker")
    picker.get_by_role("button", name="Clear").click()
    open_pdf = page.get_by_role("button", name="Open PDF")
    expect(open_pdf).to_be_disabled()
    expect(count).to_have_text("Select at least one badge.")
    picker.get_by_role("checkbox", name="Jo", exact=False).check()
    page.keyboard.press("Escape")
    expect(open_pdf).to_be_enabled()
    expect(count).to_have_text("1 of 2 selected")

    with page.expect_response(lambda r: r.url.endswith("/badges.pdf?q=Comets&badges=1")) as sent:
        page.get_by_label("Width (mm)", exact=True).fill("101.6")
    request = sent.value.request
    assert sent.value.headers["content-type"] == "application/pdf"
    assert "badge_width=101.6" in request.post_data
    jo = team.contacts.get(name="Jo")
    assert f"picks=c{jo.pk}&" in request.post_data
