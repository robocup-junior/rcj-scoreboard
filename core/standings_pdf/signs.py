"""One field, room or league sign per page, optionally on the tournament artwork."""

import re
from dataclasses import dataclass
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from .render import _BOLD, _REGULAR, _lines, _measure, _wrap, validate_box

SIGN_FONTS = {
    "Source Sans Pro": (_REGULAR, _BOLD),
    "Helvetica": ("Helvetica", "Helvetica-Bold"),
    "Times": ("Times-Roman", "Times-Bold"),
    "Courier": ("Courier", "Courier-Bold"),
}


@dataclass(frozen=True)
class Sign:
    kind: str
    name: str


def _centered(page, text, font, cx, cy, width, height):
    # Keep ordinary words intact. Let _wrap split unusually long unbroken names so
    # one room code or a name without spaces doesn't shrink the whole sign.
    longest = max((_measure(word, font, 1) for word in text.split()), default=1)
    # Leave a fraction of a point so rounding cannot push a final letter onto its own line.
    size = min(height / 1.15, (width - 0.1) / max(1, min(longest, 10)))
    while True:
        lines = _wrap(text, width, font, size)
        leading = size * 1.15
        if len(lines) * leading <= height:
            break
        size *= 0.95

    # Center the capital letters (about 0.65 em high) around each line's midpoint.
    baseline = cy + (len(lines) - 1) * leading / 2 - size * 0.325
    for line in lines:
        left = cx - _measure(line, font, size) / 2
        _lines(page, [line], left, baseline + size, font, size)
        baseline -= leading


def render_signs(
    tournament: str,
    signs: list[Sign],
    *,
    background=None,
    box=None,
    font="Source Sans Pro",
    name_color="#000000",
    accent_color="#333333",
) -> bytes:
    """The placement box uses the same top-left page fractions as the standings editor."""
    if not signs:
        raise ValueError("Select at least one sign.")
    if font not in SIGN_FONTS:
        raise ValueError("Choose a font from the list.")
    regular, bold = SIGN_FONTS[font]
    if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in (name_color, accent_color)):
        raise ValueError("Choose a name color and an accent color.")
    ink, accent = HexColor(name_color), HexColor(accent_color)
    if background is None:
        size = landscape(A4)
        left = bottom = 24
        width, height = size[0] - 48, size[1] - 48
        image = None
    else:
        size = validate_box(background, box)
        x, y, w, h = box
        left, bottom = x * size[0], (1 - y - h) * size[1]
        width, height = w * size[0], h * size[1]
        image = ImageReader(BytesIO(background))

    output = BytesIO()
    page = Canvas(output, pagesize=size)
    page.setTitle(f"{tournament} - Signs")
    cx = left + width / 2
    for sign in signs:
        if image:
            page.drawImage(image, 0, 0, *size)
            page.setFillGray(1)
            page.rect(left, bottom, width, height, stroke=0, fill=1)
        page.setFillColor(accent)
        _centered(
            page, sign.kind.upper(), bold, cx, bottom + height * 0.9, width * 0.4, height * 0.09
        )
        page.setStrokeColor(accent)
        page.setLineWidth(max(0.5, height * 0.003))
        for side in (-1, 1):
            y = bottom + height * 0.9
            page.line(cx + side * width * 0.23, y, cx + side * width * 0.45, y)

        page.setFillColor(ink)
        _centered(page, sign.name, bold, cx, bottom + height / 2, width * 0.9, height * 0.64)
        page.setFillColor(accent)
        _centered(page, tournament, regular, cx, bottom + height * 0.1, width * 0.9, height * 0.08)
        page.showPage()
    page.save()
    return output.getvalue()
