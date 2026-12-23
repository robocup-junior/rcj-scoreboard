"""The print layout of a map (:mod:`rescue.maps.maps_pdf`): the orientation and the scale it is fitted
with, as plain numbers."""

import pytest

from rescue.maps import maps_pdf

TILE = maps_pdf.TILE_MM


@pytest.mark.sweep
@pytest.mark.parametrize(
    "tiles, landscape",
    [((6, 7), False), ((7, 6), True), ((8, 2), True), ((2, 8), False)],
    ids=["tall", "wide", "very wide", "very tall"],
)
def test_the_orientation_follows_the_shape_of_the_map(tiles, landscape):
    assert maps_pdf.fit(tiles[0] * TILE, tiles[1] * TILE).landscape is landscape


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


@pytest.mark.sweep
def test_a_map_smaller_than_the_page_prints_at_real_size_not_enlarged():
    placed = maps_pdf.fit(0.5 * TILE, 0.5 * TILE)  # 15 cm square fits an A4 as it is
    assert placed.n == 1 and (placed.w, placed.h) == (150, 150)


@pytest.mark.sweep
def test_the_map_keeps_its_proportions_on_every_page_and_paper():
    for paper in maps_pdf.PAPERS:
        for tiles in ((6, 7), (7, 6), (12, 3), (3, 12), (1, 1)):
            placed = maps_pdf.fit(tiles[0] * TILE, tiles[1] * TILE, paper)
            assert placed.w / placed.h == pytest.approx(tiles[0] / tiles[1])


@pytest.mark.sweep
def test_a3_prints_a_map_bigger_than_a4_does():
    assert maps_pdf.fit(6 * TILE, 7 * TILE, "a3").n < maps_pdf.fit(6 * TILE, 7 * TILE, "a4").n


@pytest.mark.sweep
@pytest.mark.parametrize("n, cm", [(1, 10), (10, 50), (20, 100), (40, 200), (5000, 1000)])
def test_the_scale_bar_is_the_longest_round_length_that_prints_short_enough(n, cm):
    assert maps_pdf.scale_bar_cm(n) == cm
    if n > 1:  # at 1:1 not even the shortest bar prints within the limit: it is used all the same
        assert cm * 10 / n <= maps_pdf.BAR_MAX_MM


@pytest.mark.sweep
@pytest.mark.parametrize("tile_mm, detail", [(5, 1), (30, 4), (300, 6)])
def test_the_picture_detail_gives_about_200_dpi_and_stays_in_range(tile_mm, detail):
    assert maps_pdf.detail_for(tile_mm) == detail
