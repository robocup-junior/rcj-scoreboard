"""Render badges to one PDF on the server, so every print station gets the same sheets.

Badges sit in a grid centred across the page, its top at the margin; crop marks outside the grid
show the cut lines when a page holds more than one badge. With one badge per page the page is the
badge. Each face: the kind's artwork covering the badge, or (also when a colour is set) a band at
the bottom in the kind's colour with the kind's name; above it the event, the name (bold, at most
two lines, shrunk to fit; a write-in rule when blank), the team or sport line and the role.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from math import floor

import pypdfium2 as pdfium
from django.utils.translation import gettext as _
from PIL import Image, UnidentifiedImageError
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from core import pdf_text
from core.artwork_files import read
from core.pdf_text import BOLD, REGULAR

MM = 72 / 25.4
DEFAULT_COLOUR = "#4a4a4a"
BAND = 0.24  # of the badge height
CROP_OFFSET = 1.5  # mm between the grid and a crop mark
CROP_LENGTH = 5  # mm, at most
ARTWORK_MAX_PX = 2000


@dataclass(frozen=True)
class Sheet:
    """Badge and paper size in millimetres."""

    badge_width: float
    badge_height: float
    paper_width: float = 210
    paper_height: float = 297
    margin: float = 10
    one_per_page: bool = False

    @classmethod
    def of(cls, layout) -> Sheet:
        """From a ``BadgeLayout`` or the cleaned data of its form."""
        get = layout.get if isinstance(layout, dict) else lambda name: getattr(layout, name)
        return cls(
            *(
                float(get(name))
                for name in ("badge_width", "badge_height", "paper_width", "paper_height", "margin")
            ),
            one_per_page=bool(get("one_per_page")),
        )

    @property
    def page(self) -> tuple[float, float]:
        if self.one_per_page:
            return self.badge_width, self.badge_height
        return self.paper_width, self.paper_height

    @property
    def grid(self) -> tuple[int, int]:
        """Columns and rows of badges on a page; 0 when the badge does not fit."""
        if self.one_per_page:
            return 1, 1
        cols = floor((self.paper_width - 2 * self.margin) / self.badge_width + 1e-9)
        rows = floor((self.paper_height - 2 * self.margin) / self.badge_height + 1e-9)
        return max(cols, 0), max(rows, 0)

    @property
    def per_page(self) -> int:
        cols, rows = self.grid
        return cols * rows

    @property
    def origin(self) -> tuple[float, float]:
        """The grid's left edge and top edge, from the page's left and top."""
        if self.one_per_page:
            return 0, 0
        cols = self.grid[0]
        return (self.paper_width - cols * self.badge_width) / 2, self.margin


def artwork_png(data: bytes) -> bytes:
    """Flatten an uploaded PNG, JPEG or one-page PDF to a PNG of at most 2000 px a side.

    Raises ``ValueError`` with a message for the form."""
    if data[:5] == b"%PDF-":
        try:
            with pdfium.PdfDocument(data) as doc:
                if len(doc) != 1:
                    raise ValueError(_("Choose a PDF with just one page."))
                page = doc[0]
                scale = ARTWORK_MAX_PX / max(page.get_size())
                image = page.render(scale=scale, optimize_mode="print").to_pil()
        except pdfium.PdfiumError as exc:
            raise ValueError(_("Choose a readable PDF without a password.")) from exc
    else:
        try:
            image = Image.open(BytesIO(data))
            if image.format not in ("PNG", "JPEG"):
                raise ValueError(_("Choose a PNG, JPEG or PDF file."))
            if image.width * image.height > 40_000_000:
                raise ValueError(_("Choose a smaller image, at most 40 megapixels."))
            image.load()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError(_("Choose a PNG, JPEG or PDF file.")) from exc
    image.thumbnail((ARTWORK_MAX_PX, ARTWORK_MAX_PX))
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    out = BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _ink(colour: str):
    """Black or white text, whichever reads better on ``colour``."""
    c = HexColor(colour)
    luminance = 0.2126 * c.red + 0.7152 * c.green + 0.0722 * c.blue
    return (0, 0, 0) if luminance > 0.55 else (1, 1, 1)


class _Face:
    """What one kind prints with, prepared once per PDF."""

    def __init__(self, kind):
        self.name = kind.name if kind else ""
        artwork = read(kind.artwork) if kind else b""
        self.artwork = ImageReader(BytesIO(artwork)) if artwork else None
        colour = kind.colour if kind else ""
        self.band = colour or (DEFAULT_COLOUR if self.artwork is None else "")


def _badge(c: Canvas, badge, face: _Face, event: str, x, y, w, h):
    c.saveState()
    clip = c.beginPath()
    clip.rect(x, y, w, h)
    c.clipPath(clip, stroke=0, fill=0)
    if face.artwork is not None:
        iw, ih = face.artwork.getSize()
        scale = max(w / iw, h / ih)
        dw, dh = iw * scale, ih * scale
        c.drawImage(face.artwork, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh, mask="auto")
    pad = min(w, h) * 0.07
    inner = w - 2 * pad
    band = h * BAND if face.band else 0
    if band:
        c.setFillColor(HexColor(face.band))
        c.rect(x, y, w, band, stroke=0, fill=1)
        c.setFillColorRGB(*_ink(face.band))
        size = min(h * 0.1, 14)
        text = pdf_text.fit(face.name, inner, BOLD, size)
        pdf_text.draw(c, text, x + w / 2, y + band / 2 - size * 0.35, BOLD, size, centre=True)

    top = y + h - pad
    size = min(h * 0.075, 9)
    c.setFillGray(0.35)
    pdf_text.draw(c, pdf_text.fit(event, inner, REGULAR, size), x + pad, top - size, REGULAR, size)
    top -= size * 1.6

    c.setFillGray(0)
    details = [badge.group, badge.role if badge.role.lower() != face.name.lower() else ""]
    detail_size = min(h * 0.08, 11)
    detail_top = y + band + pad / 2 + sum(1 for line in details if line) * detail_size * 1.3
    size = min(h * 0.17, 26)
    if badge.name:
        lines = pdf_text.wrap(badge.name, inner, BOLD, size)
        # Shrink a long name before it pushes the detail lines off the badge.
        while (len(lines) > 2 or top - (len(lines) * 1.15 + 0.35) * size < detail_top) and size > 6:
            size -= 0.5
            lines = pdf_text.wrap(badge.name, inner, BOLD, size)
        if len(lines) > 2:
            lines = [lines[0], pdf_text.fit(" ".join(lines[1:]), inner, BOLD, size)]
        for line in lines:
            top -= size
            pdf_text.draw(c, line, x + pad, top, BOLD, size)
            top -= size * 0.15
    else:
        top -= size * 1.2
        c.setLineWidth(0.6)
        c.setStrokeGray(0.4)
        c.line(x + pad, top, x + w - pad, top)
    top -= size * 0.35

    size = detail_size
    for line in details:
        if line and top - size > y + band + pad / 2:
            top -= size
            pdf_text.draw(c, pdf_text.fit(line, inner, REGULAR, size), x + pad, top, REGULAR, size)
            top -= size * 0.3
    if not band and face.name:
        size = min(h * 0.1, 14)
        pdf_text.draw(c, pdf_text.fit(face.name, inner, BOLD, size), x + pad, y + pad, BOLD, size)
    c.restoreState()


def _crop_marks(c: Canvas, sheet: Sheet, count: int):
    """Marks on every cut line of the page's filled grid, outside it."""
    cols, rows = sheet.grid
    used_rows = min(rows, -(-count // cols))
    used_cols = cols if used_rows > 1 else count
    pw, ph = sheet.page
    left, top = sheet.origin
    bw, bh = sheet.badge_width, sheet.badge_height
    right, bottom = left + used_cols * bw, top + used_rows * bh
    c.setLineWidth(0.25)
    c.setStrokeGray(0)

    def mark(room):
        return min(CROP_LENGTH, room - CROP_OFFSET)

    up, down = mark(top), mark(ph - bottom)
    side_l, side_r = mark(left), mark(pw - right)
    for i in range(used_cols + 1):
        x = (left + i * bw) * MM
        if up > 0:
            c.line(x, (ph - top + CROP_OFFSET) * MM, x, (ph - top + CROP_OFFSET + up) * MM)
        if down > 0:
            c.line(x, (ph - bottom - CROP_OFFSET) * MM, x, (ph - bottom - CROP_OFFSET - down) * MM)
    for j in range(used_rows + 1):
        y = (ph - top - j * bh) * MM
        if side_l > 0:
            c.line((left - CROP_OFFSET) * MM, y, (left - CROP_OFFSET - side_l) * MM, y)
        if side_r > 0:
            c.line((right + CROP_OFFSET) * MM, y, (right + CROP_OFFSET + side_r) * MM, y)


def render(badges, kinds: dict, sheet: Sheet, event: str) -> bytes:
    """The PDF of ``badges`` (``core.views.badges.Badge``), with ``kinds`` by key."""
    per_page = sheet.per_page
    if per_page < 1:
        raise ValueError(_("The badge does not fit on the paper."))
    out = BytesIO()
    pw, ph = sheet.page
    c = Canvas(out, pagesize=(pw * MM, ph * MM), pageCompression=1)
    c.setTitle(f"Badges · {event}")  # not translated
    faces: dict[str, _Face] = {}
    cols = sheet.grid[0]
    left, top = sheet.origin
    w, h = sheet.badge_width * MM, sheet.badge_height * MM
    badges = list(badges)
    for start in range(0, len(badges), per_page):
        page = badges[start : start + per_page]
        if per_page > 1:
            _crop_marks(c, sheet, len(page))
        for i, badge in enumerate(page):
            face = faces.get(badge.kind)
            if face is None:
                face = faces[badge.kind] = _Face(kinds.get(badge.kind))
            row, col = divmod(i, cols)
            x = (left + col * sheet.badge_width) * MM
            y = (ph - top - (row + 1) * sheet.badge_height) * MM
            _badge(c, badge, face, event, x, y, w, h)
        c.showPage()
    c.save()
    return out.getvalue()
