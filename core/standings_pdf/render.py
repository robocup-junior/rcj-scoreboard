"""Lay out printable pages and draw the ordered standings supplied by a sport."""

from dataclasses import dataclass
from io import BytesIO
from math import ceil

import pypdfium2 as pdfium
from django.utils.translation import gettext as _
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from core.pdf_text import BOLD, REGULAR, draw, measure, wrap

_SCALE = 2  # 144 dpi. The preview and printed background use the very same pixels.


@dataclass(frozen=True)
class Table:
    """One sport's standings. The first columns are Team or Rank, Team."""

    title: str
    headers: list[str]
    rows: list[list[str]]


def template_png(pdf: bytes) -> bytes:
    """Flatten the artwork once on upload, without retaining any interactive PDF content."""
    out = BytesIO()
    try:
        with pdfium.PdfDocument(pdf) as doc:
            if len(doc) != 1:
                raise ValueError(_("Choose a PDF with just one page."))
            page = doc[0]
            short, long = sorted(page.get_size())
            if short > 1224 or long > 1728 or page.get_width() < 200 or page.get_height() < 140:
                raise ValueError(_("Choose a page large enough for a table and no larger than A2."))
            bitmap = page.render(scale=_SCALE, optimize_mode="print")
            bitmap.to_pil().save(out, format="PNG")
    except pdfium.PdfiumError as exc:
        raise ValueError(_("Choose a readable PDF without a password.")) from exc
    return out.getvalue()


def _page_size(background):
    with Image.open(BytesIO(background)) as image:
        return image.width / _SCALE, image.height / _SCALE


def validate_box(background, box):
    """Validate (left, top, width, height) as fractions of the preview, return paper size."""
    width, height = _page_size(background)
    x, y, w, h = box
    if not (0 <= x < x + w <= 1.000001 and 0 <= y < y + h <= 1.000001):
        raise ValueError(_("Draw the whole box inside the page."))
    if w * width < 200 or h * height < 140:
        raise ValueError(_("Draw a larger box, at least 71 mm wide and 50 mm high."))
    return width, height


class PageLayout:
    """Paper size and content box (left, bottom, width, height) in PDF points."""

    def __init__(self, background, box, *, plain_size, margin):
        if background is None:
            self.size = plain_size
            width, height = plain_size
            self.box = (margin, margin, width - 2 * margin, height - 2 * margin)
            self._image = None
        else:
            self.size = validate_box(background, box)
            width, height = self.size
            # The editor measures from the top left, PDF from the bottom left.
            x, y, w, h = box
            self.box = (x * width, (1 - y - h) * height, w * width, h * height)
            self._image = ImageReader(BytesIO(background))

    def draw_background(self, page):
        if self._image is not None:
            page.drawImage(self._image, 0, 0, *self.size)
            page.setFillGray(1)
            page.rect(*self.box, stroke=0, fill=1)


def _columns(table, width):
    """Repeat the rank and team alongside each band of a wide table, e.g. many rounds."""
    n = len(table.headers)
    team = table.headers.index("Team")  # not translated
    fixed = list(range(team + 1))
    natural = []
    for i, header in enumerate(table.headers):
        title = measure(header, BOLD, 9)
        content = max((measure(str(row[i]), REGULAR, 10) for row in table.rows), default=0)
        natural.append(max(24, ceil(max(title, content)) + 11))

    # Reserve room for one score even on narrow templates. Give explanatory text
    # (e.g. "Decided by") more space if the table has only a few columns.
    widths = [min(64, w) for w in natural]
    widths[team] = min(110, width - sum(widths[:team]) - 64)
    start = team + 1
    while True:
        free = width - sum(widths[: team + 1])
        stop = start
        while stop < n and (stop == start or widths[stop] <= free):
            free -= widths[stop]
            stop += 1
        indices = fixed + list(range(start, stop))
        sizes = [widths[i] for i in indices]
        for j, i in enumerate(indices):
            if i > team and natural[i] > sizes[j]:
                extra = min(free / 2, natural[i] - sizes[j])
                sizes[j] += extra
                free -= extra
        sizes[team] += free
        yield list(zip(indices, sizes, strict=True))
        if stop == n:
            return
        start = stop


def _hatch(page, x, y, width, height):
    """Light diagonal rules behind every second row, with no solid toner fill."""
    page.setStrokeGray(0.78)
    page.setLineWidth(0.35)
    page.lines(
        [
            (x + max(0, i), y + max(0, -i), x + min(width, i + height), y + min(height, width - i))
            for i in range(-int(height), int(width), 5)
        ]
    )


def _stack(page, lines, x, top, font, size):
    """Draw ``lines`` one below the other from ``top``; return where the next line would start."""
    for line in lines:
        draw(page, line, x, top - size, font, size)
        top -= size + 3
    return top


def _heading(page, tournament, title, left, top, width):
    page.setFillGray(0.3)
    number = f"Page {page.getPageNumber()}"  # not translated
    draw(page, number, left + width - 5 - measure(number, REGULAR, 9), top - 4 - 9, REGULAR, 9)
    top = _stack(page, wrap(tournament, width - 65, REGULAR, 9), left + 5, top - 4, REGULAR, 9)
    page.setFillGray(0.06)
    top = _stack(page, wrap(title, width - 10, BOLD, 16), left + 5, top - 4, BOLD, 16) - 8
    page.setStrokeGray(0.05)
    page.setLineWidth(1.3)
    page.line(left, top, left + width, top)
    return top


def _draw_row(page, cells, columns, left, top, height, *, header=False):
    font, size = (BOLD, 9) if header else (REGULAR, 10)
    x = left
    for lines, (_column, width) in zip(cells, columns, strict=True):
        y = top - (height - len(lines) * (size + 3)) / 2 + 1
        _stack(page, lines, x + 5, y, font, size)
        x += width


def render_pdf(tournament: str, tables: list[Table], *, background=None, box=None) -> bytes:
    """Start each table on a fresh page. Never split one team between pages."""
    if not any(table.rows for table in tables):
        raise ValueError(_("There are no standings to print."))
    layout = PageLayout(background, box, plain_size=A4, margin=36)
    left, bottom, width, height = layout.box
    output = BytesIO()
    page = Canvas(output, pagesize=layout.size)
    page.setTitle(f"{tournament} - Standings")  # not translated

    for table in tables:
        for columns in _columns(table, width):
            headings = [wrap(table.headers[i], w - 10, BOLD, 9) for i, w in columns]
            row = 0
            while row < len(table.rows):
                layout.draw_background(page)
                top = _heading(page, tournament, table.title, left, bottom + height, width)
                header_height = 12 * max(map(len, headings)) + 8
                _draw_row(page, headings, columns, left, top, header_height, header=True)
                top -= header_height
                page.setLineWidth(0.6)
                page.line(left, top, left + width, top)
                first = row
                while row < len(table.rows):
                    cells = [wrap(table.rows[row][i], w - 10, REGULAR, 10) for i, w in columns]
                    row_height = 13 * max(map(len, cells)) + 9
                    if top - row_height < bottom + 1:
                        break
                    if row % 2:
                        _hatch(page, left, top - row_height, width, row_height)
                    _draw_row(page, cells, columns, left, top, row_height)
                    top -= row_height
                    row += 1
                if row == first:
                    raise ValueError(
                        _("This table needs more room. Draw a larger box or use plain paper.")
                    )
                page.showPage()
    page.save()
    return output.getvalue()
