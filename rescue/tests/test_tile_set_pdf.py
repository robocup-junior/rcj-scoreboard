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


@pytest.mark.sweep
def test_a_full_size_tile_fills_a_square_page_and_the_a3_page_cuts_1_5_mm_off_each_side():
    full = text(pdf.parse("full", None), designs(1))
    assert re.search(r"q 1 1 1 rg 0 0 850\.3937 850\.3937 re f", full)
    a3 = text(pdf.parse("a3", None), designs(1))
    left, width = re.search(r"q 1 1 1 rg (-[\d.]+) [\d.]+ ([\d.]+) [\d.]+ re f", a3).groups()
    assert float(left) == pytest.approx(-1.5 * pdf.MM_PT, abs=0.001)
    assert float(width) == pytest.approx(300 * pdf.MM_PT, abs=0.001)  # wider than the 297 mm page


@pytest.mark.sweep
def test_the_a3_page_has_a_100_mm_ruler_cut_marks_and_the_tiles_name_and_role():
    body = text(pdf.parse("a3", None), designs(1, role="start"))
    strokes = [
        tuple(map(float, m)) for m in re.findall(r"([\d.]+) ([\d.]+) m ([\d.]+) ([\d.]+) l S", body)
    ]
    horizontal = [(x1, x2, y) for x1, y, x2, y2 in strokes if y == y2]
    lengths = [round((x2 - x1) / pdf.MM_PT, 2) for x1, x2, _ in horizontal]
    assert lengths.count(100) == 1  # the ruler
    marks = [y for (_, _, y), length in zip(horizontal, lengths, strict=True) if length == pdf.CUT]
    assert len(marks) == 4 and len(set(marks)) == 2  # both ends of the tile, left and right
    assert "(Tile 0) Tj" in body and "(Start) Tj" in body and "100 mm, scale 1:1" in body


@pytest.mark.sweep
@pytest.mark.parametrize(("scale", "per_page"), [(2, 1), (5, 12), (10, 35), (30, 238)])
def test_the_overviews_grid_follows_its_scale_which_is_printed_on_every_page(scale, per_page):
    layout = pdf.parse("sheet", str(scale))
    assert layout.per_page == per_page
    body = text(layout, designs(per_page + 1))
    assert body.count("/Type /Page ") == 2
    assert f"scale 1:{scale} " in body and "Page 2 of 2" in body


@pytest.mark.sweep
def test_a_long_name_is_cut_to_fit_under_its_tile_and_an_empty_drawing_keeps_its_name():
    layout = pdf.parse("sheet", "30")
    long = RescueTileDesign(name="A very long tile name that cannot fit", shapes=[])
    body = text(layout, [long])
    assert (
        "(A very long tile name that cannot fit) Tj" not in body and "\x85) Tj" in body
    )  # cut, with an ellipsis
    assert "(Empty drawing) Tj" in text(
        pdf.parse("sheet", None), [RescueTileDesign(name="Empty drawing")]
    )


@pytest.mark.parametrize(
    ("key", "scale"),
    [("sheet", "1"), ("sheet", "31"), ("sheet", "x"), ("sheet", "2.5"), ("a4", None)],
)
def test_a_request_for_something_that_is_not_printed_is_refused(key, scale):
    with pytest.raises(ValueError, match=r"format|scale"):
        pdf.parse(key, scale)


@pytest.mark.sweep
def test_the_defaults_are_the_overview_at_1_to_5_and_a_full_size_format_ignores_the_scale():
    assert pdf.parse(None, "") == pdf.Layout(pdf.SHEET, 5)
    assert pdf.parse("a3", "9").scale == 1


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("key", "scale", "name"),
    [
        ("sheet", "5", "line-tiles-1.pdf"),
        ("sheet", "3", "line-tiles-1-scale-1-3.pdf"),
        ("full", None, "line-tiles-1-full-size.pdf"),
        ("a3", None, "line-tiles-1-full-size-a3.pdf"),
    ],
)
def test_the_file_name_says_the_format_and_a_scale_other_than_the_default(key, scale, name):
    assert pdf.parse(key, scale).file_name("line-tiles-1") == name


def test_the_dialogs_options_are_the_layouts_the_pdf_is_printed_from():
    options = {o["key"]: o for o in pdf.options(30, "line-tiles-1")}
    assert list(options) == ["sheet", "full", "a3"] and "sra3" not in str(options).lower()
    assert sorted(options["sheet"]["variants"], key=int) == [str(n) for n in range(2, 31)]
    assert options["sheet"]["variants"]["5"]["pages"] == 3
    assert options["a3"]["variants"]["1"]["pages"] == 30
    assert options["a3"]["variants"]["1"]["ruler"][2] == 100
