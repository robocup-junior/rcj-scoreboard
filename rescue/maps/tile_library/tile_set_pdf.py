"""A set of Line tiles as a PDF to print (D92): every tile drawn from its shapes on a square 6 cm
across (scale 1:5, a tile being 30 cm), three to a row and four rows to an A4 page, its name under it.

The page and the objects are written by :func:`rescue.maps.targets_pdf.assemble` (the project has no PDF
library). A drawing is vector (lines with round ends, filled areas, the green markers); a picture design
(a shipped tile the converter could not trace) is the committee's picture, embedded.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable, Iterable

from rescue.maps import targets_pdf
from rescue.maps.targets_pdf import MARGIN, PAGE_H, PAGE_W, PT_PER_CM, _num, _text
from rescue.maps.tile_library import drawing
from rescue.models import RescueTileDesign

SCALE = 5  # 1:5
TILE = round(drawing.SIZE_MM / 10 / SCALE * PT_PER_CM, 2)  # the tile's side in points: 6 cm
MM = TILE / drawing.SIZE_MM  # one millimetre of the drawing in points
COLUMNS, ROWS = 3, 4
CELL_W = (PAGE_W - 2 * MARGIN) / COLUMNS
CELL_H = TILE + 0.9 * PT_PER_CM  # room for the name
PER_PAGE = COLUMNS * ROWS
NAME_CHARS = 30


def _rgb(colour: str, op: str) -> str:
    h = colour.lstrip("#")
    return " ".join(_num(int(h[i : i + 2], 16) / 255) for i in (0, 2, 4)) + f" {op}"


def _path(points, x0: float, y0: float) -> str:
    """A path through ``points`` (mm, y down) on the tile whose bottom left corner is (x0, y0)."""
    steps = [f"{_num(x0 + x * MM)} {_num(y0 + (drawing.SIZE_MM - y) * MM)}" for x, y in points]
    return f"{steps[0]} m " + " ".join(f"{p} l" for p in steps[1:])


def _shape(shape: dict, x0: float, y0: float) -> str:
    colour = shape["colour"]
    if shape["kind"] == drawing.MARKER:
        half = drawing.MARKER_MM / 2
        x, y = shape["points"][0]
        corners = [
            (x - half, y - half),
            (x + half, y - half),
            (x + half, y + half),
            (x - half, y + half),
        ]
        return f"{_rgb(colour, 'rg')} {_path(corners, x0, y0)} h f"
    points = drawing.flatten(shape)
    if shape["kind"] == "area":
        outline = shape["width"]
        paint = f"{_rgb(colour, 'RG')} {_num(outline * MM)} w B" if outline else "f"
        return f"{_rgb(colour, 'rg')} {_path(points, x0, y0)} h {paint}"
    return f"{_rgb(colour, 'RG')} {_num(shape['width'] * MM)} w {_path(points, x0, y0)} S"


def _picture(image: str, load: Callable[[str], tuple[int, int, bytes] | None], found: dict):
    """The name of the image object of picture file ``image`` (read once), None when it can't be read."""
    if image not in found:
        read = load(image)
        found[image] = read and (f"Im{len(found) + 1}", read)
    return found[image]


def _tile(design, column: int, row: int, load, pictures: dict) -> str:
    x0 = MARGIN + column * CELL_W + (CELL_W - TILE) / 2
    top = PAGE_H - MARGIN - row * CELL_H
    y0 = top - TILE
    out = [
        f"q 1 1 1 rg {_num(x0)} {_num(y0)} {_num(TILE)} {_num(TILE)} re f",
        f"{_num(x0)} {_num(y0)} {_num(TILE)} {_num(TILE)} re W n",
    ]
    if design.kind == RescueTileDesign.Kind.DRAWING:
        out.append("1 J 1 j")
        out += [_shape(s, x0, y0) for s in drawing.canonical_shapes(design.shapes)]
    elif found := _picture(design.image, load, pictures):
        out.append(f"{_num(TILE)} 0 0 {_num(TILE)} {_num(x0)} {_num(y0)} cm /{found[0]} Do")
    out.append(f"Q 0.6 G 0.5 w {_num(x0)} {_num(y0)} {_num(TILE)} {_num(TILE)} re S 0 g")
    name = design.name if len(design.name) <= NAME_CHARS else design.name[: NAME_CHARS - 1] + "…"
    out.append(_text("F2", 10, x0, y0 - 12, name))
    if design.role != RescueTileDesign.Role.NORMAL:
        out.append(_text("F1", 8, x0, y0 - 22, design.get_role_display()))
    return "\n".join(out)


def render(
    designs: Iterable[RescueTileDesign], load: Callable[[str], tuple[int, int, bytes] | None]
) -> bytes:
    """The PDF of ``designs``, in their order; ``load`` reads a picture file by name as ``(width,
    height, RGB bytes)`` (None: not found, the tile is left blank). One empty page when there are none."""
    designs = list(designs)
    pictures: dict = {}
    chunks = [designs[i : i + PER_PAGE] for i in range(0, len(designs), PER_PAGE)] or [[]]
    streams = []
    for n, chunk in enumerate(chunks, 1):
        body = [_tile(d, i % COLUMNS, i // COLUMNS, load, pictures) for i, d in enumerate(chunk)]
        note = f"Rescue Line tiles, scale 1:{SCALE} (a tile is 30 cm, 6 cm here). Page {n} of {len(chunks)}."
        streams.append("\n".join([*body, _text("F1", 8, MARGIN, MARGIN / 2, note)]))
    images = {
        name: (w, h, zlib.compress(data))
        for found in pictures.values()
        if found
        for name, (w, h, data) in [found]
    }
    return targets_pdf.assemble(streams, images)
