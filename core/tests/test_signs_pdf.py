"""Measure the signs on the actual PDF pages, in points."""

import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import A4, landscape

from core.standings_pdf.signs import Sign, render_signs


def test_plain_signs_get_one_landscape_sheet_each_in_selection_order():
    signs = [Sign("Field", "A1"), Sign("Room", "Zürich"), Sign("League", "Rescue Line")]
    with pdfium.PdfDocument(render_signs("Winter Open", signs)) as pdf:
        assert len(pdf) == len(signs)
        for page, sign in zip(pdf, signs, strict=True):
            assert page.get_size() == pytest.approx(landscape(A4))
            words = page.get_textpage().get_text_bounded().split()
            assert words == [sign.kind.upper(), *sign.name.split(), "Winter", "Open"]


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
