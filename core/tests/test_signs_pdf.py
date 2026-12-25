"""Measure the signs on the actual PDF pages, in points."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from PIL import Image

from core.standings_pdf.render import Table, render_pdf
from core.standings_pdf.signs import Sign, render_signs


def _artwork(size, color):
    png = BytesIO()
    Image.new("RGB", size, color).save(png, format="PNG")
    return png.getvalue()


@pytest.mark.sweep
def test_signs_and_standings_clear_the_same_box_on_artwork():
    sheet = {"background": _artwork((1200, 800), "blue"), "box": (0.15, 0.1, 0.7, 0.6)}
    signs = render_signs("Open", [Sign("Room", "A")], **sheet)
    standings = render_pdf("Open", [Table("Final", ["Team"], [["One"]])], **sheet)
    for data in (signs, standings):
        with pdfium.PdfDocument(data) as pdf:
            # Measure the white area from the top left, as in the placement editor.
            image = pdf[0].render().to_pil().convert("L")
            white = image.point(lambda gray: gray == 255)
            assert white.getbbox() == (90, 40, 510, 280)


@pytest.mark.sweep
def test_artwork_surrounds_the_box_and_long_names_fit_without_truncation():
    name = "Robotics" * 15
    data = render_signs(
        "Winter Open",
        [Sign("Room", name)],
        background=_artwork((800, 1000), "blue"),
        box=(0.1, 0.2, 0.5, 0.28),
    )
    with pdfium.PdfDocument(data) as pdf:
        page = pdf[0]
        assert page.get_size() == (400, 500)
        image = page.render().to_pil()
        assert image.getpixel((20, 120)) == (0, 0, 255)
        assert image.getpixel((42, 102)) == (255, 255, 255)
        assert name in "".join(page.get_textpage().get_text_bounded().split())
        for item in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_TEXT]):
            x, y, right, top = item.get_bounds()
            assert 40 <= x < right <= 240
            assert 260 <= y < top <= 400


def test_pdf_uses_event_colors_and_falls_back_for_letters_outside_the_selected_font():
    data = render_signs(
        "Winter Open",
        [Sign("Room", "Žilina Łódź")],
        font="Times",
        name_color="#103653",
        accent_color="#08796b",
    )
    with pdfium.PdfDocument(data) as pdf:
        page = pdf[0]
        words = page.get_textpage().get_text_bounded().split()
        assert "ŽilinaŁódź" in "".join(words)
        fonts = {
            item.get_font().get_base_name()
            for item in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_TEXT])
        }
        assert {"Times-Roman", "Times-Bold"} <= fonts
        image = page.render().to_pil().convert("RGB")
        width, height = image.size
        assert (16, 54, 83) in image.crop(
            (0, height // 4, width, height * 3 // 4)
        ).get_flattened_data()
        assert (8, 121, 107) in image.crop((0, 0, width, height // 4)).get_flattened_data()
