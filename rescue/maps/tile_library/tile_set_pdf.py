"""A set of Line tiles as a PDF to print (D92, Shape 48): every tile drawn from its shapes, in one of
three formats (:data:`FORMATS`), the tile being 30 cm across at full size.

- ``sheet``, the overview on A4: tiles at a scale from 1:2 to 1:30 (1:5 unless asked), as many to a page as
  fit, each with its name (cut to fit) and, when it is not a normal tile, its role under it. The scale is
  printed on every page.
- ``full``, full size on 30 x 30 cm pages for a print shop: one tile a page, edge to edge. The page holds the
  tile and nothing else, since a pattern must not carry a label; the order of the pages is the order of the
  tiles the tab shows, and the file name says what the file is.
- ``a3``, full size on borderless A3 (297 x 420 mm): one tile a page. The page is 3 mm narrower than the tile,
  which is centred, so 1.5 mm of its left and right edges are cut off. Cut marks stand on the tile's top and
  bottom edges, the name and role under it, and under them a 100 mm ruler (with the scale 1:1) to check the
  print is not scaled.

A tile is a drawing (lines with round ends, filled areas, the green markers); a drawing without shapes is an
empty square. The page and the objects are written by :func:`rescue.maps.targets_pdf.assemble` (the
project has no PDF library).

Page counts, file names and the page geometry the dialog draws come from the same :class:`Layout` that
:func:`render` prints from, so what the dialog says is what the download holds.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.i18n.catalogs import ENGLISH
from rescue.maps import targets_pdf
from rescue.maps.targets_pdf import _num, _text
from rescue.maps.tile_library import drawing
from rescue.models import RescueTileDesign

MM_PT = 72 / 25.4
SIZE = drawing.SIZE_MM  # a tile is 300 mm across
MARGIN = 10  # mm, around the grid of the overview
GAP = 3  # mm, the least between two tiles of the overview
DEFAULT_SCALE = 5
SCALES = range(2, 31)  # the overview's 1:N
RULER = 100  # mm
A3_TOP = 60  # mm from the top of the A3 page to the tile
A3_NAME_Y, A3_ROLE_Y, A3_RULER_Y = 370, 376, 393  # mm from the top: baselines and the ruler's line
CUT = 10  # mm, the length of a cut mark
NAME_FACTOR = 0.6  # a bold Helvetica letter is about this many ems wide, for cutting a name to fit


@dataclass(frozen=True)
class Format:
    key: str
    label: str
    hint: str
    page: tuple[float, float]  # mm
    suffix: str  # of the file name
    # Where a one-tile-a-page format puts the tile (mm from the top); None: a grid.
    top: float | None = None


SHEET = Format(
    "sheet",
    gettext_lazy("Overview on A4"),
    gettext_lazy(
        "Many small tiles to a page with their names: shelf labels, or the set for the local organizer."
    ),
    (210, 297),
    "",
)
FULL = Format(
    "full",
    gettext_lazy("Full size, 30 × 30 cm pages"),  # noqa: RUF001
    gettext_lazy("One tile a page at 100 %, edge to edge: for a print shop with square paper."),
    (SIZE, SIZE),
    "-full-size",
    top=0,
)
A3 = Format(
    "a3",
    gettext_lazy("Full size on A3, borderless"),
    gettext_lazy(
        "One tile a page at 100 %, for a pattern to tape along. A3 is 29.7 cm wide, so 1.5 mm of the tile is "
        "lost left and right; cut top and bottom along the marks. Print borderless with the expansion set to "
        "its minimum, then check the 100 mm ruler."
    ),
    (297, 420),
    "-full-size-a3",
    top=A3_TOP,
)
FORMATS = (SHEET, FULL, A3)


@dataclass(frozen=True)
class Layout:
    """A format and, for the overview, its scale 1:``scale`` (the full size formats are 1:1)."""

    format: Format = SHEET
    overview: int = DEFAULT_SCALE  # the overview's N; the full size formats ignore it

    @property
    def scale(self) -> int:
        return self.overview if self.format is SHEET else 1

    @property
    def tile(self) -> float:
        """The tile's side in mm."""
        return SIZE / self.scale

    @property
    def name_size(self) -> int:
        """The font size of a name in points; a small tile has a small name."""
        return 11 if self.format is A3 else 10 if self.tile >= 50 else 6

    @property
    def cell(self) -> tuple[float, float]:
        """The room of one tile of the overview in mm: its width and the tile with its name block."""
        if self.format.top is not None:
            return self.format.page
        usable = self.format.page[0] - 2 * MARGIN
        return usable / self.columns, self.tile + 0.9 * self.name_size

    @property
    def columns(self) -> int:
        if self.format.top is not None:
            return 1
        return max(1, int((self.format.page[0] - 2 * MARGIN) // (self.tile + GAP)))

    @property
    def rows(self) -> int:
        if self.format.top is not None:
            return 1
        return max(1, int((self.format.page[1] - 2 * MARGIN) // self.cell[1]))

    @property
    def per_page(self) -> int:
        return self.columns * self.rows

    def slot(self, i: int) -> tuple[float, float]:
        """Where the ``i``-th tile of a page is, as its top left corner in mm from the page's."""
        if self.format.top is not None:
            return (self.format.page[0] - SIZE) / 2, self.format.top
        cell_w, cell_h = self.cell
        row, column = divmod(i, self.columns)
        return (
            MARGIN + column * cell_w + (cell_w - self.tile) / 2,
            MARGIN + row * cell_h,
        )

    def pages(self, count: int) -> int:
        """How many pages ``count`` tiles take (an empty set still prints one)."""
        return max(1, math.ceil(count / self.per_page))

    def file_name(self, stem: str) -> str:
        """The file's name for the tiles called ``stem``: the overview at another scale says which."""
        scale = (
            f"-scale-1-{self.scale}" if self.format is SHEET and self.scale != DEFAULT_SCALE else ""
        )
        return f"{stem}{self.format.suffix}{scale}.pdf"

    def geometry(self) -> dict:
        """What the dialog draws of one page, in mm from its top left corner."""
        a3 = self.format is A3
        return {
            "page": list(self.format.page),
            "tile": self.tile,
            "columns": self.columns,
            "rows": self.rows,
            "origin": list(self.slot(0)),
            "cell": list(self.cell),
            "names": self.format is not FULL,
            "cuts": [A3_TOP, A3_TOP + SIZE] if a3 else [],
            "ruler": [(self.format.page[0] - RULER) / 2, A3_RULER_Y, RULER] if a3 else None,
        }


def parse(key: str | None, scale: str | None) -> Layout:
    """The layout a request asks for (format key and overview scale, each None or empty for its default);
    ValueError, with a sentence, when it asks for something this does not print."""
    chosen = {f.key: f for f in FORMATS}.get(key or SHEET.key)
    if chosen is None:
        raise ValueError(
            _("The format is one of %(formats)s.") % {"formats": ", ".join(f.key for f in FORMATS)}
        )
    if chosen is not SHEET:
        return Layout(chosen)
    try:
        n = int(scale or DEFAULT_SCALE)
    except ValueError:
        n = 0
    if n not in SCALES:
        raise ValueError(
            _("The scale is a whole number from %(low)s to %(high)s (1:%(low)s to 1:%(high)s).")
            % {"low": SCALES[0], "high": SCALES[-1]}
        )
    return Layout(chosen, n)


def options(count: int, stem: str) -> list[dict]:
    """What the export dialog offers for ``count`` tiles: each format with, for each of its scales, the
    page count, the file name and the page's geometry."""
    return [
        {
            "key": f.key,
            "label": f.label,
            "hint": f.hint,
            "scaled": f is SHEET,
            "variants": {
                str(n): {
                    "pages": (layout := Layout(f, n)).pages(count),
                    "file": layout.file_name(stem),
                    **layout.geometry(),
                }
                for n in (SCALES if f is SHEET else (1,))
            },
        }
        for f in FORMATS
    ]


def _rgb(colour: str, op: str) -> str:
    h = colour.lstrip("#")
    return " ".join(_num(int(h[i : i + 2], 16) / 255) for i in (0, 2, 4)) + f" {op}"


def _path(points, x0: float, y0: float, k: float) -> str:
    """A path through ``points`` (mm of the drawing, y down) on the tile whose bottom left corner is (x0, y0)
    in points, ``k`` points to a mm of the drawing."""
    steps = [f"{_num(x0 + x * k)} {_num(y0 + (SIZE - y) * k)}" for x, y in points]
    return f"{steps[0]} m " + " ".join(f"{p} l" for p in steps[1:])


def _shape(shape: dict, x0: float, y0: float, k: float) -> str:
    colour = shape["colour"]
    if shape["kind"] == drawing.MARKER:
        return f"{_rgb(colour, 'rg')} {_path(drawing.marker_corners(shape), x0, y0, k)} h f"
    points = drawing.flatten(shape)
    if shape["kind"] == "area":
        outline = shape["width"]
        paint = f"{_rgb(colour, 'RG')} {_num(outline * k)} w B" if outline else "f"
        return f"{_rgb(colour, 'rg')} {_path(points, x0, y0, k)} h {paint}"
    return f"{_rgb(colour, 'RG')} {_num(shape['width'] * k)} w {_path(points, x0, y0, k)} S"


def _fit(name: str, width_mm: float, size: int) -> str:
    """``name`` cut, with an ellipsis, to fit ``width_mm`` at font size ``size``."""
    room = max(2, int(width_mm * MM_PT / (size * NAME_FACTOR)))
    return name if len(name) <= room else name[: room - 1] + "…"


def _tile(design: RescueTileDesign, x_mm: float, y_mm: float, layout: Layout, height: float) -> str:
    """The tile at (x_mm, y_mm) of a page ``height`` points high, its outline (the overview only)."""
    side = layout.tile * MM_PT
    x0 = x_mm * MM_PT
    y0 = height - y_mm * MM_PT - side
    box = f"{_num(x0)} {_num(y0)} {_num(side)} {_num(side)} re"
    out = [f"q 1 1 1 rg {box} f", f"{box} W n", "1 J 1 j"]
    k = side / SIZE
    out += [_shape(s, x0, y0, k) for s in drawing.canonical_shapes(design.shapes)]
    out.append("Q" + (f" 0.6 G 0.5 w {box} S 0 g" if layout.format is SHEET else ""))
    return "\n".join(out)


def _label(
    design: RescueTileDesign, x: float, name_y: float, role_y: float, size: int, room: float
) -> list[str]:
    """The name and, for a tile that is not a normal one, its role: ``x`` and the baselines in points."""
    out = [_text("F2", size, x, name_y, _fit(design.name, room, size))]
    if design.role != RescueTileDesign.Role.NORMAL:
        out.append(_text("F1", size - 2, x, role_y, design.get_role_display()))
    return out


def _line(x1: float, y1: float, x2: float, y2: float) -> str:
    return f"{_num(x1)} {_num(y1)} m {_num(x2)} {_num(y2)} l S"


def _a3_extras(design: RescueTileDesign, layout: Layout, height: float) -> list[str]:
    """Cut marks on the tile's top and bottom edges, its name and role under it, the 100 mm ruler."""
    width = layout.format.page[0]
    y = lambda mm: height - mm * MM_PT  # noqa: E731
    out = ["0 G 0.5 w"]
    for cut in (A3_TOP, A3_TOP + SIZE):
        out += [
            _line(0, y(cut), CUT * MM_PT, y(cut)),
            _line((width - CUT) * MM_PT, y(cut), width * MM_PT, y(cut)),
        ]
    left = 2 * CUT * MM_PT
    out += _label(design, left, y(A3_NAME_Y), y(A3_ROLE_Y), layout.name_size, width - 4 * CUT)
    x0 = (width - RULER) / 2
    out.append(_line(x0 * MM_PT, y(A3_RULER_Y), (x0 + RULER) * MM_PT, y(A3_RULER_Y)))
    for i in range(RULER // 10 + 1):  # a tick every 10 mm, longer at 0, 50 and 100
        out.append(
            _line(
                (x0 + i * 10) * MM_PT,
                y(A3_RULER_Y),
                (x0 + i * 10) * MM_PT,
                y(A3_RULER_Y - (5 if i % 5 == 0 else 2.5)),
            )
        )
    out.append("0 g")
    out.append(_text("F1", 8, x0 * MM_PT, y(A3_RULER_Y + 5), f"{RULER} mm, scale 1:1"))
    return out


def _page(chunk: list[RescueTileDesign], layout: Layout, number: int, pages: int) -> str:
    height = layout.format.page[1] * MM_PT
    out = []
    for i, design in enumerate(chunk):
        x, y = layout.slot(i)
        out.append(_tile(design, x, y, layout, height))
        if layout.format is SHEET:
            size, room = layout.name_size, layout.tile
            base = height - (y + layout.tile) * MM_PT
            out += _label(design, x * MM_PT, base - 1.2 * size, base - 2.2 * size, size, room)
        elif layout.format is A3:
            out += _a3_extras(design, layout, height)
    if layout.format is SHEET:
        note = (
            f"Rescue Line tiles, scale 1:{layout.scale} (a tile is 30 cm, {round(layout.tile / 10, 1):g} cm here). "  # not translated
            f"Page {number} of {pages}."
        )
        out.append(_text("F1", 8, MARGIN * MM_PT, MARGIN * MM_PT / 2, note))
    return "\n".join(out)


def render(designs: Iterable[RescueTileDesign], layout: Layout | None = None) -> bytes:
    """The PDF of ``designs``, in their order, laid out as ``layout``; one empty page when there are none.
    Printed in English, like every PDF."""
    designs = list(designs)
    layout = layout or Layout()
    n = layout.per_page
    chunks = [designs[i : i + n] for i in range(0, len(designs), n)] or [[]]
    with translation.override(ENGLISH):  # the names of the roles
        streams = [
            _page(chunk, layout, number, len(chunks)) for number, chunk in enumerate(chunks, 1)
        ]
    return targets_pdf.assemble(
        streams, page=(layout.format.page[0] * MM_PT, layout.format.page[1] * MM_PT)
    )
