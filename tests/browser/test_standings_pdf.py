"""Pointer drawing and alignment with the scaled artwork need a real layout engine."""

from io import BytesIO

import pytest
from django.urls import reverse
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from tests.browser.picklist import pick


def _upload_sheet(page):
    document = BytesIO()
    canvas = Canvas(document, pagesize=(600, 800))
    canvas.drawString(40, 750, "Tournament")
    canvas.save()
    page.locator("#artwork").set_input_files(
        {"name": "sheet.pdf", "mimeType": "application/pdf", "buffer": document.getvalue()}
    )


def test_drag_from_bottom_right_sets_relative_coordinates(host_page, smoke):
    """The preview is much smaller than the original page. Test the reverse drag, too."""
    page = host_page
    page.goto(
        reverse(
            "tournament:stage_standings_pdf",
            kwargs={
                "slug": smoke.tournament.slug,
                "abbrev": smoke.league.abbrev,
                "pk": smoke.stage.pk,
            },
        )
    )
    _upload_sheet(page)
    sheet = page.locator("[data-pdf-sheet] img")
    expect(sheet).to_be_visible()
    rect = sheet.bounding_box()
    page.mouse.move(rect["x"] + rect["width"] * 0.9, rect["y"] + rect["height"] * 0.8)
    page.mouse.down()
    page.mouse.move(rect["x"] + rect["width"] * 0.1, rect["y"] + rect["height"] * 0.2)
    page.mouse.up()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("sheet.pdf")).to_be_visible()
    expect(sheet).to_be_visible()
    rect = sheet.bounding_box()  # The saved notice may move the preview.
    area = page.locator("[data-pdf-box]").bounding_box()
    for key, ratio in (("x", 0.1), ("y", 0.2), ("width", 0.8), ("height", 0.6)):
        dimension = rect["width" if key in ("x", "width") else "height"]
        origin = rect[key] if key in ("x", "y") else 0
        assert abs(area[key] - origin - dimension * ratio) <= 2


def test_sign_download_keeps_the_upload_for_another_batch(host_page, smoke):
    """The browser downloads a blob without navigating away or losing the selected file."""
    page = host_page
    page.goto(reverse("tournament:locations", kwargs={"slug": smoke.tournament.slug}))
    page.get_by_role("link", name="Print signs").click()
    pick(page.locator("#sign-font"), "Times")
    expect(page.locator("[data-pdf-hint] strong")).to_have_css("font-family", "Times, serif")
    page.get_by_label("Name color").fill("#103653")
    expect(page.locator("[data-pdf-hint] strong")).to_have_css("color", "rgb(16, 54, 83)")
    _upload_sheet(page)
    expect(page.locator("[data-pdf-box] strong")).to_have_css("color", "rgb(16, 54, 83)")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download with artwork").click()
    assert download.value.failure() is None
    assert page.locator("#artwork").evaluate("input => input.files[0].name") == "sheet.pdf"


@pytest.mark.console_errors_ok("The server rejects the unreadable replacement with HTTP 400.")
def test_invalid_replacement_disables_the_previous_artwork(host_page, smoke):
    """The preview and download must refer to the same file in the browser."""
    page = host_page
    page.goto(reverse("tournament:venue_signs", kwargs={"slug": smoke.tournament.slug}))
    _upload_sheet(page)
    branded = page.get_by_role("button", name="Download with artwork")
    expect(branded).to_be_enabled()
    page.locator("#artwork").set_input_files(
        {"name": "broken.pdf", "mimeType": "application/pdf", "buffer": b"broken"}
    )
    expect(page.locator("[data-pdf-status].text-danger")).to_be_visible()
    expect(page.locator("[data-pdf-sheet]")).to_be_hidden()
    expect(branded).to_be_disabled()
    expect(page.get_by_role("button", name="Download plain PDF")).to_be_enabled()
