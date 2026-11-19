"""The Fields & rooms page (#553): a column header opens the location's panel, and a rename saved
there shows in the header."""

from playwright.sync_api import expect

from core.tests.factories import FieldFactory


def test_renaming_a_field_from_its_column_header(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    field = FieldFactory(tournament=smoke.tournament, name="Field 7", short_name="F7")
    field.leagues.set([smoke.league])
    page.goto(f"/t/{smoke.tournament.slug}/fields/?day={smoke.tournament.start_date.isoformat()}")

    page.locator(".cal2-lhbtn", has_text="Field 7").first.click()
    panel = page.locator("[data-loc-panel]")
    expect(panel).to_be_visible()
    expect(page.locator("[data-loc-title]")).to_have_text("Field 7")
    page.locator("[data-loc-name]").fill("Pitch 7")
    page.locator("[data-loc-save]").click()

    expect(page.locator(".cal2-lhbtn", has_text="Pitch 7").first).to_be_visible()
    expect(page.locator(".cal2-lhbtn", has_text="Field 7")).to_have_count(0)
    field.refresh_from_db()
    assert field.name == "Pitch 7"
