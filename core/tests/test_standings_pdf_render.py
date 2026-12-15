"""Check the downloadable page, including its paper coordinates, with PDFium."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from core.standings_pdf.render import Table, render_pdf, template_png, validate_box


def _artwork(size=(400, 500), pages=1):
    output = BytesIO()
    canvas = Canvas(output, pagesize=size)
    for _ in range(pages):
        canvas.setFillColorRGB(1, 0, 0)
        canvas.rect(0, 0, *size, stroke=0, fill=1)
        canvas.drawString(2, 2, "Unprinted metadata")
        canvas.showPage()
    canvas.save()
    return output.getvalue()


@pytest.mark.parametrize(
    "pdf",
    [b"not a PDF", _artwork(pages=2), _artwork(size=(2000, 2000))],
    ids=["unreadable", "two-pages", "oversized"],
)
def test_artwork_must_be_one_readable_print_sized_page(pdf):
    with pytest.raises(ValueError):
        template_png(pdf)


def test_box_needs_room_for_the_team_and_a_score():
    with pytest.raises(ValueError):
        validate_box(template_png(_artwork()), (0, 0, 0.3, 0.9))


def test_overflow_repeats_artwork_and_headings_inside_the_selected_box():
    names = ["Praha", "Łódź", "Κρήτη", "東京", "서울", "München", "Tromsø"]
    table = Table(
        "Final",
        ["Rank", "Team", "Points"],
        [[str(i), name, "54"] for i, name in enumerate(names, 1)],
    )
    # Top-left coordinates in the editor become a lower-left origin in PDF.
    data = render_pdf(
        "Open", [table], background=template_png(_artwork()), box=(0.1, 0.2, 0.5, 0.28)
    )
    with pdfium.PdfDocument(data) as document:
        assert len(document) > 1
        pages = []
        for page in document:
            assert page.get_size() == (400, 500)
            assert page.render().to_pil().getpixel((5, 5)) == (255, 0, 0)
            text = page.get_textpage().get_text_bounded()
            assert "Unprinted metadata" not in text
            assert "Final" in text and "Rank Team Points" in text
            for item in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_TEXT]):
                x, y, right, top = item.get_bounds()
                assert 40 <= x < right <= 240
                assert 260 <= y <= top <= 400
                # PDFium reports zero height for CJK text without a local fallback font.
                if y == top:
                    assert not item.get_font().is_embedded
            pages.append(text)
        assert [token for page in pages for token in page.split() if token in names] == names


def test_wide_table_repeats_team_and_wraps_long_names_without_losing_rounds():
    scores = [f"{i}.35" for i in range(10, 40)]
    name = "Robotics" * 15
    headers = ["Team", *(f"Round {i}" for i in range(len(scores)))]
    table = Table("Rescue", headers, [[name, *scores]])
    with pdfium.PdfDocument(render_pdf("Open", [table])) as document:
        assert len(document) > 1
        pages = [page.get_textpage().get_text_bounded() for page in document]
        assert all(name in "".join(page.split()) for page in pages)
        assert [token for page in pages for token in page.split() if "." in token] == scores


def test_plain_paper_has_a_band_of_diagonal_lines_on_the_second_row():
    table = Table("Swiss", ["Team"], [["One"], ["Two"], ["Three"]])
    with pdfium.PdfDocument(render_pdf("Open", [table])) as document:
        page = document[0]
        rows = list(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_TEXT]))[-3:]
        paths = list(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_PATH]))
        _, bottom, _, top = paths[-1].get_bounds()
        assert rows[0].get_bounds()[1] > top
        assert bottom < rows[1].get_bounds()[1] < top
        assert rows[2].get_bounds()[3] < bottom


def test_box_too_small_for_one_row_is_refused():
    # 200 x 140 points passes the minimum box, but one team wraps onto more lines than fit.
    table = Table("Final", ["Rank", "Team", "Points"], [["1", "Robotics " * 15, "54"]])
    render_pdf("Open", [table])
    with pytest.raises(ValueError, match="needs more room"):
        render_pdf("Open", [table], background=template_png(_artwork()), box=(0, 0, 0.5, 0.28))
