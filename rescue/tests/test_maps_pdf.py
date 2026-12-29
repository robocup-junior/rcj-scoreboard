"""The print layout of a map (:mod:`rescue.maps.maps_pdf`): the orientation and the scale it is fitted
with, as plain numbers."""

import pytest

from rescue.maps import maps_pdf

TILE = maps_pdf.TILE_MM


def test_a_map_larger_than_the_page_is_shrunk_by_a_whole_scale_that_fits_and_is_never_cut():
    placed = maps_pdf.fit(6 * TILE, 7 * TILE)  # 1.8 m by 2.1 m
    assert placed.n == 10  # 1800 mm over the 186 mm between the margins is 9.7: rounded up
    assert placed.w == pytest.approx(180) and placed.h == pytest.approx(210)
    assert placed.tile_mm == 30
    # inside the margins, the header and the footer, and centred
    assert (
        placed.x >= maps_pdf.MARGIN_MM and placed.x + placed.w <= placed.page_w - maps_pdf.MARGIN_MM
    )
    assert placed.y >= maps_pdf.MARGIN_MM + maps_pdf.FOOTER_MM
    assert placed.y + placed.h <= placed.page_h - maps_pdf.MARGIN_MM - maps_pdf.HEADER_MM
    assert placed.x - maps_pdf.MARGIN_MM == pytest.approx(
        placed.page_w - maps_pdf.MARGIN_MM - placed.x - placed.w
    )
