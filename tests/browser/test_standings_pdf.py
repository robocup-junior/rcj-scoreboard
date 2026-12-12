"""Pointer drawing and alignment with the scaled artwork need a real layout engine."""

from io import BytesIO

from django.urls import reverse
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas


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
    document = BytesIO()
    canvas = Canvas(document, pagesize=(600, 800))
    canvas.drawString(40, 750, "Tournament")
    canvas.save()
    page.locator("#artwork").set_input_files(
        {"name": "sheet.pdf", "mimeType": "application/pdf", "buffer": document.getvalue()}
    )
    sheet = page.locator("[data-pdf-sheet] img")
    expect(sheet).to_be_visible()
    rect = sheet.bounding_box()
    page.mouse.move(rect["x"] + rect["width"] * 0.9, rect["y"] + rect["height"] * 0.8)
    page.mouse.down()
    page.mouse.move(rect["x"] + rect["width"] * 0.1, rect["y"] + rect["height"] * 0.2)
    page.mouse.up()
    page.get_by_role("button", name="Save template").click()
    expect(page.get_by_text("sheet.pdf")).to_be_visible()
    rect = sheet.bounding_box()  # The saved notice may move the preview.
    area = page.locator("[data-pdf-box]").bounding_box()
    for key, ratio in (("x", 0.1), ("y", 0.2), ("width", 0.8), ("height", 0.6)):
        dimension = rect["width" if key in ("x", "width") else "height"]
        origin = rect[key] if key in ("x", "y") else 0
        assert abs(area[key] - origin - dimension * ratio) <= 2
