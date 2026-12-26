"""The tile set PDF (Shape 48): the three formats, their page counts and file names, the A3 page's marks and
ruler, the overview's scales."""

import re

import pytest

from rescue.maps.tile_library import tile_set_pdf as pdf
from rescue.models import RescueTileDesign

ACROSS = {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]}
A3_PT = (841.89, 1190.55)  # 297 x 420 mm
SQUARE_PT = (850.39, 850.39)  # 30 x 30 cm
A4_PT = (595.28, 841.89)


def designs(count, **extra):
    return [RescueTileDesign(name=f"Tile {i}", shapes=[ACROSS], **extra) for i in range(count)]


def text(layout, tiles):
    return pdf.render(tiles, layout).decode("latin-1")


def media_boxes(body):
    return [tuple(map(float, m)) for m in re.findall(r"/MediaBox \[0 0 (\S+) (\S+)\]", body)]


@pytest.mark.parametrize(
    ("key", "size", "pages"),
    [("sheet", A4_PT, 3), ("full", SQUARE_PT, 25), ("a3", A3_PT, 25)],
)
def test_a_format_prints_its_page_size_and_the_page_count_the_dialog_gives(key, size, pages):
    layout = pdf.parse(key, None)
    body = text(layout, designs(25))
    boxes = media_boxes(body)
    assert len(boxes) == layout.pages(25) == pages
    assert all(box == pytest.approx(size, abs=0.01) for box in boxes)
    assert (
        text(layout, []).count("/Type /Page ") == layout.pages(0) == 1
    )  # an empty set prints a page


@pytest.mark.parametrize(
    ("key", "scale"),
    [("sheet", "1"), ("sheet", "31"), ("sheet", "x"), ("sheet", "2.5"), ("a4", None)],
)
def test_a_request_for_something_that_is_not_printed_is_refused(key, scale):
    with pytest.raises(ValueError, match=r"format|scale"):
        pdf.parse(key, scale)


def test_the_dialogs_options_are_the_layouts_the_pdf_is_printed_from():
    options = {o["key"]: o for o in pdf.options(30, "line-tiles-1")}
    assert list(options) == ["sheet", "full", "a3"] and "sra3" not in str(options).lower()
    assert sorted(options["sheet"]["variants"], key=int) == [str(n) for n in range(2, 31)]
    assert options["sheet"]["variants"]["5"]["pages"] == 3
    assert options["a3"]["variants"]["1"]["pages"] == 30
    assert options["a3"]["variants"]["1"]["ruler"][2] == 100
