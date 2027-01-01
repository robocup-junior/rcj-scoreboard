"""The cognitive targets of a Maze map as a PDF to print and cut out: each target 5 cm across, five
rings drawn as circles, and under it the state it stands for, so printed targets can be told apart.

The ring colours as printed come from the cognitive-target generator of the Rescue CMS
(``public/javascripts/cognitive_target.js`` of https://github.com/robocup-junior/rcj-rescue-cms,
MIT licence):

    The MIT License (MIT)

    Copyright (c) 2016 Fredrik Lofgren

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
    BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
    NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
    DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

There is no PDF library in the project, so :func:`render` writes the few objects it needs itself:
A4 pages, vector circles (four Bézier curves each), the standard Helvetica fonts (the text stays
extractable) and uncompressed streams.
"""

from __future__ import annotations

PT_PER_CM = 72 / 2.54
PAGE_W, PAGE_H = 595.28, 841.89
DIAMETER = round(5 * PT_PER_CM, 2)  # 141.73 pt: 5 cm across, ring i (1 = centre) is i cm
MARGIN = PT_PER_CM
COLUMNS, ROWS = 3, 3
CELL_W = (PAGE_W - 2 * MARGIN) / COLUMNS
CELL_H = DIAMETER + 2.5 * PT_PER_CM  # the empty space between targets is where to cut
PER_PAGE = COLUMNS * ROWS
KAPPA = 0.5522847498  # a quarter circle as a Bézier curve

#: The printed colours of the rings, by the rule's colour letters.
COLOURS = {
    "K": "#000000",
    "R": "#ee0000",
    "Y": "#ffff00",
    "G": "#00b050",
    "B": "#00b0f0",
}


def _num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _rgb(colour: str) -> str:
    h = COLOURS.get(colour, "#808080").lstrip("#")
    return " ".join(_num(int(h[i : i + 2], 16) / 255) for i in (0, 2, 4))


def _circle(cx: float, cy: float, r: float) -> str:
    k = KAPPA * r
    points = [
        f"{_num(cx + r)} {_num(cy)} m",
        f"{_num(cx + r)} {_num(cy + k)} {_num(cx + k)} {_num(cy + r)} {_num(cx)} {_num(cy + r)} c",
        f"{_num(cx - k)} {_num(cy + r)} {_num(cx - r)} {_num(cy + k)} {_num(cx - r)} {_num(cy)} c",
        f"{_num(cx - r)} {_num(cy - k)} {_num(cx - k)} {_num(cy - r)} {_num(cx)} {_num(cy - r)} c",
        f"{_num(cx + k)} {_num(cy - r)} {_num(cx + r)} {_num(cy - k)} {_num(cx + r)} {_num(cy)} c",
    ]
    return "\n".join(points)


def _text(font: str, size: int, x: float, y: float, text: str) -> str:
    raw = text.encode("cp1252", "replace").decode("latin-1")
    escaped = raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /{font} {size} Tf {_num(x)} {_num(y)} Td ({escaped}) Tj ET"


def _target(target: dict, column: int, row: int) -> str:
    cx = MARGIN + column * CELL_W + CELL_W / 2
    cy = PAGE_H - MARGIN - row * CELL_H - PT_PER_CM / 2 - DIAMETER / 2
    out = ["0.25 w 0.5 G"]
    rings = target["rings"]
    for i in range(len(rings), 0, -1):  # outside in, so each smaller ring lies on top
        out.append(f"{_rgb(rings[i - 1])} rg")
        out.append(_circle(cx, cy, DIAMETER / 2 * i / len(rings)))
        out.append("B")
    left = cx - DIAMETER / 2
    below = cy - DIAMETER / 2
    out.append("0 g")
    out.append(_text("F2", 14, left, below - 18, target["state"]))
    out.append(_text("F1", 9, left, below - 31, target["label"]))
    return "\n".join(out)


def render(targets: list[dict]) -> bytes:
    """The PDF of ``targets`` (``{"rings": [colour letters, centre first], "state": text, "label":
    text}``), nine to an A4 page; one empty page when there are none."""
    pages = [targets[i : i + PER_PAGE] for i in range(0, len(targets), PER_PAGE)] or [[]]
    return assemble(
        [
            "\n".join(_target(t, n % COLUMNS, n // COLUMNS) for n, t in enumerate(page))
            for page in pages
        ]
    )


def assemble(streams: list[str], page: tuple[float, float] = (PAGE_W, PAGE_H)) -> bytes:
    """A PDF with one page (A4, or ``page`` points wide and high) per content stream (PDF operators
    as text). The fonts ``/F1`` (Helvetica) and ``/F2`` (Helvetica-Bold) are on every page."""
    # objects 1 catalog, 2 pages, 3 and 4 fonts, then a page and its content per page
    bodies: list[bytes] = [b"", b"", b"", b""]
    kids = []
    for content in streams:
        stream = content.encode("latin-1")
        content_no = len(bodies) + 2
        kids.append(f"{len(bodies) + 1} 0 R")
        bodies.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_num(page[0])} {_num(page[1])}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_no} 0 R >>".encode()
        )
        bodies.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    bodies[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    bodies[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    for n, name in ((2, "Helvetica"), (3, "Helvetica-Bold")):
        bodies[n] = (
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>"
        ).encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(bodies, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(bodies) + 1,
        xref,
    )
    return bytes(out)


def targets_of(doc: dict) -> list[dict]:
    """One entry for :func:`render` per cognitive target (a placement whose option has rings)
    with a full pattern (the Checks card names the others)."""
    from rescue.elements import options as element_options
    from rescue.maps import model as map_model
    from rescue.maps.rings import rings_state

    found = []
    types = map_model.types(doc)
    for e in map_model.ordered(doc["elements"]):
        element_type = types[e["type"]]
        ring = element_options.ring_rule(element_type)
        if ring is None or not element_options.has_rings(
            element_options.option_of(element_type, e)
        ):
            continue
        rings = e["attrs"].get(ring[0])
        state = rings_state(rings, ring[1])
        if state is None:
            continue
        x, y, z = e["tile"]
        found.append(
            {
                "rings": rings,
                "state": state or "No option",
                "label": e["attrs"].get("name")
                or f"{element_type['name']} @ ({x + 1}, {y + 1}{f', floor {z}' if z else ''})",
            }
        )
    return found
