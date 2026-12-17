"""The maps of a stage as a PDF to print: one map to a page, on A4 (or A3), drawn to a known scale.

A Rescue Line and a Maze tile are both 30 cm, so a map's real size is its tiles times 300 mm. Each map
gets the page orientation that lets it be printed larger and is scaled by a **whole** ``1:n`` (never
stretched, never cut: it is the same factor on both sides, rounded up so the map fits), which the footer
prints with the size of a tile on paper and a scale bar of round real length, so a judge can measure the
paper. The header names the map, the stage, the league and the tournament; the footer says which page it
is and which paper it is on. The margins are 12 mm, which every printer keeps.

:func:`fit` is the pure calculation; :func:`render` draws the pages with ReportLab (the embedded fonts of
:mod:`core.pdf_text`, so any name prints). The map pictures are Pillow images from
:mod:`rescue.map_render`, drawn at about 200 dpi on the paper.
"""

from __future__ import annotations

import io
import math
from collections.abc import Iterable
from dataclasses import dataclass

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from core import pdf_text
from core.pdf_text import BOLD, REGULAR

#: Paper in mm, portrait (width, height).
PAPERS = {"a4": (210.0, 297.0), "a3": (297.0, 420.0)}
MARGIN_MM = 12.0
HEADER_MM = 16.0
FOOTER_MM = 18.0
TILE_MM = 300.0  # a Line and a Maze tile are 30 cm
#: The real lengths a scale bar may have, in cm, and the longest it may print.
BAR_CM = (10, 20, 50, 100, 200, 500, 1000)
BAR_MAX_MM = 60.0
DPI = 200  # of the map picture on the paper
PT_PER_MM = 72 / 25.4


@dataclass(frozen=True)
class Fit:
    """Where a map goes on its page. Lengths in mm, ``x`` and ``y`` of the lower left corner of the
    map on the page (y up); ``n`` is the scale denominator (1:n), ``tile_mm`` a tile on paper."""

    page_w: float
    page_h: float
    landscape: bool
    n: int
    x: float
    y: float
    w: float
    h: float

    @property
    def tile_mm(self) -> float:
        return TILE_MM / self.n


def _scale(map_w: float, map_h: float, avail_w: float, avail_h: float) -> int:
    """The smallest whole ``n`` for which the map at 1:n fits the space (never under 1)."""
    return max(1, math.ceil(max(map_w / avail_w, map_h / avail_h)))


def fit(map_w_mm: float, map_h_mm: float, paper: str = "a4") -> Fit:
    """The orientation and scale for a map of ``map_w_mm`` by ``map_h_mm`` of real size on ``paper``:
    the orientation that gives the smaller ``n`` (the bigger print); on a tie the one the map's own
    shape asks for (a wide map lands on a landscape page). The map is centred in what the margins,
    the header and the footer leave."""
    short, long_ = PAPERS[paper]
    best = None
    for landscape in (map_w_mm > map_h_mm, map_w_mm <= map_h_mm):  # the map's own shape first
        page_w, page_h = (long_, short) if landscape else (short, long_)
        avail_w = page_w - 2 * MARGIN_MM
        avail_h = page_h - 2 * MARGIN_MM - HEADER_MM - FOOTER_MM
        n = _scale(map_w_mm, map_h_mm, avail_w, avail_h)
        if best is None or n < best[0]:
            best = (n, landscape, page_w, page_h, avail_w, avail_h)
    n, landscape, page_w, page_h, avail_w, avail_h = best
    w, h = map_w_mm / n, map_h_mm / n
    return Fit(
        page_w=page_w,
        page_h=page_h,
        landscape=landscape,
        n=n,
        x=MARGIN_MM + (avail_w - w) / 2,
        y=MARGIN_MM + FOOTER_MM + (avail_h - h) / 2,
        w=w,
        h=h,
    )


def scale_bar_cm(n: int) -> int:
    """The real length in cm of the scale bar at 1:n: the longest round length that prints within
    :data:`BAR_MAX_MM` (the shortest when none does)."""
    fitting = [cm for cm in BAR_CM if cm * 10 / n <= BAR_MAX_MM]
    return fitting[-1] if fitting else BAR_CM[0]


def detail_for(tile_mm: float) -> int:
    """The pixel multiplier (1 to 6) that gives a tile about :data:`DPI` on the paper."""
    pixels = tile_mm / 25.4 * DPI
    return max(1, min(6, round(pixels / 64)))


@dataclass(frozen=True)
class Page:
    """One map to print: its picture and what the picture's pixels mean (``pitch_px``: pixels of
    one 30 cm tile) and the lines the page says about it."""

    image: object  # a PIL image
    pitch_px: float
    title: str
    subtitle: str
    note: str = ""


def render(pages: Iterable[Page], paper: str = "a4") -> bytes:
    """The PDF of ``pages``, one per map in order, each on its own fitted page."""
    pages = list(pages)
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    for number, page in enumerate(pages, 1):
        extent = (
            page.image.width / page.pitch_px * TILE_MM,
            page.image.height / page.pitch_px * TILE_MM,
        )
        placed = fit(*extent, paper)
        canvas.setPageSize((placed.page_w * PT_PER_MM, placed.page_h * PT_PER_MM))
        _draw(canvas, page, placed, number, len(pages), paper)
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def _draw(canvas, page: Page, placed: Fit, number: int, total: int, paper: str) -> None:
    mm = PT_PER_MM
    left, right = MARGIN_MM * mm, (placed.page_w - MARGIN_MM) * mm
    width = right - left
    top = (placed.page_h - MARGIN_MM) * mm
    canvas.drawImage(
        ImageReader(page.image),
        placed.x * mm,
        placed.y * mm,
        placed.w * mm,
        placed.h * mm,
    )
    canvas.setStrokeColorRGB(0.6, 0.6, 0.6)
    canvas.setLineWidth(0.5)
    canvas.rect(placed.x * mm, placed.y * mm, placed.w * mm, placed.h * mm)
    pdf_text.draw(canvas, pdf_text.fit(page.title, width, BOLD, 16), left, top - 14, BOLD, 16)
    pdf_text.draw(
        canvas, pdf_text.fit(page.subtitle, width, REGULAR, 10), left, top - 28, REGULAR, 10
    )
    base = (MARGIN_MM + FOOTER_MM) * mm
    canvas.setStrokeColorRGB(0, 0, 0)
    canvas.line(left, base - 4, right, base - 4)
    orientation = "landscape" if placed.landscape else "portrait"
    scale = (
        f"Scale 1:{placed.n} (a tile is {placed.tile_mm:.0f} mm on the paper, 300 mm on the field), "
        f"{paper.upper()} {orientation}."
    )
    pdf_text.draw(
        canvas, pdf_text.fit(scale, width * 0.62, REGULAR, 9), left, base - 16, REGULAR, 9
    )
    if page.note:
        pdf_text.draw(
            canvas, pdf_text.fit(page.note, width * 0.62, REGULAR, 9), left, base - 27, REGULAR, 9
        )
    _right(canvas, f"Page {number} of {total}", right, base - 27, 9)
    _bar(canvas, placed.n, right, base - 14)


def _bar(canvas, n: int, right: float, y: float) -> None:
    """The scale bar, ending at ``right`` (points), its label over its right end."""
    cm = scale_bar_cm(n)
    length = cm * 10 / n * PT_PER_MM
    left = right - length
    canvas.setLineWidth(1)
    canvas.line(left, y, right, y)
    for x in (left, right):
        canvas.line(x, y - 2.5, x, y + 2.5)
    label = f"{cm} cm" if cm < 100 else f"{cm / 100:g} m"
    _right(canvas, f"{label} on the field", right, y + 5, 8)


def _right(canvas, text: str, right: float, y: float, size: float) -> None:
    pdf_text.draw(canvas, text, right - pdf_text.measure(text, REGULAR, size), y, REGULAR, size)
