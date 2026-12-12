"""Lay out printable pages and draw the ordered standings supplied by a sport."""

from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from math import ceil
from unicodedata import normalize

import pypdfium2 as pdfium
from font_source_sans_pro import font_files_ttf
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

_SCALE = 2  # 144 dpi. The preview and printed background use the very same pixels.
_REGULAR = "SourceSansPro"
_BOLD = "SourceSansProBold"
for face in (_REGULAR, _BOLD):
    pdfmetrics.registerFont(TTFont(face, font_files_ttf[face]))
for face in ("STSong-Light", "HYSMyeongJo-Medium", "HeiseiKakuGo-W5"):
    pdfmetrics.registerFont(UnicodeCIDFont(face))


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
                raise ValueError("Choose a PDF with just one page.")
            page = doc[0]
            short, long = sorted(page.get_size())
            if short > 1224 or long > 1728 or page.get_width() < 200 or page.get_height() < 140:
                raise ValueError("Choose a page large enough for a table and no larger than A2.")
            bitmap = page.render(scale=_SCALE, optimize_mode="print")
            bitmap.to_pil().save(out, format="PNG")
    except pdfium.PdfiumError as exc:
        raise ValueError("Choose a readable PDF without a password.") from exc
    return out.getvalue()


def _page_size(background):
    with Image.open(BytesIO(background)) as image:
        return image.width / _SCALE, image.height / _SCALE


def validate_box(background, box):
    """Validate (left, top, width, height) as fractions of the preview, return paper size."""
    width, height = _page_size(background)
    x, y, w, h = box
    if not (0 <= x < x + w <= 1.000001 and 0 <= y < y + h <= 1.000001):
        raise ValueError("Draw the whole box inside the page.")
    if w * width < 200 or h * height < 140:
        raise ValueError("Draw a larger box, at least 71 mm wide and 50 mm high.")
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


def _runs(text, font):
    # Use the standard Asian PDF fonts for CJK names outside Source Sans Pro.
    def face(char):
        code = ord(char)
        if 0xAC00 <= code <= 0xD7AF:  # Hangul
            return "HYSMyeongJo-Medium"
        if 0x3040 <= code <= 0x30FF:  # Hiragana and Katakana
            return "HeiseiKakuGo-W5"
        if 0x3400 <= code <= 0x9FFF or 0x3000 <= code <= 0x303F:  # Han and punctuation
            return "STSong-Light"
        # Standard PDF typefaces use WinAnsi. Keep names outside that alphabet
        # printable with the same embedded fonts used for standings.
        if font not in (_REGULAR, _BOLD) and not char.isascii():
            try:
                char.encode("cp1252")
            except UnicodeEncodeError:
                return _BOLD if font.endswith("-Bold") else _REGULAR
        return font

    for name, chars in groupby(text, key=face):
        yield name, "".join(chars)


def _measure(text, font, size):
    return sum(pdfmetrics.stringWidth(run, face, size) for face, run in _runs(text, font))


def _wrap(text, width, font, size):
    """Wrap at word boundaries where possible, including unspaced names and round labels."""
    result = []
    line = ""
    for word in normalize("NFC", str(text)).split():
        candidate = f"{line} {word}" if line else word
        if _measure(candidate, font, size) <= width:
            line = candidate
            continue
        if line:
            result.append(line)
        line = ""
        for char in word:
            if _measure(line + char, font, size) > width:
                result.append(line)
                line = ""
            line += char
    return [*result, line]


def _columns(table, width):
    """Repeat the rank and team alongside each band of a wide table, e.g. many rounds."""
    n = len(table.headers)
    team = table.headers.index("Team")
    fixed = list(range(team + 1))
    natural = []
    for i, header in enumerate(table.headers):
        title = _measure(header, _BOLD, 9)
        content = max((_measure(str(row[i]), _REGULAR, 10) for row in table.rows), default=0)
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


def _lines(page, lines, x, y, font, size, *, right=False):
    for line in lines:
        offset = x - _measure(line, font, size) if right else x
        for face, run in _runs(line, font):
            page.setFont(face, size)
            page.drawString(offset, y - size, run)
            offset += pdfmetrics.stringWidth(run, face, size)
        y -= size + 3
    return y


def _heading(page, tournament, title, left, top, width):
    page.setFillGray(0.3)
    _lines(
        page, [f"Page {page.getPageNumber()}"], left + width - 5, top - 4, _REGULAR, 9, right=True
    )
    names = _wrap(tournament, width - 65, _REGULAR, 9)
    top = _lines(page, names, left + 5, top - 4, _REGULAR, 9)
    page.setFillGray(0.06)
    top = _lines(page, _wrap(title, width - 10, _BOLD, 16), left + 5, top - 4, _BOLD, 16) - 8
    page.setStrokeGray(0.05)
    page.setLineWidth(1.3)
    page.line(left, top, left + width, top)
    return top


def _draw_row(page, cells, columns, left, top, height, *, header=False):
    font, size = (_BOLD, 9) if header else (_REGULAR, 10)
    x = left
    for lines, (_, width) in zip(cells, columns, strict=True):
        y = top - (height - len(lines) * (size + 3)) / 2 + 1
        _lines(page, lines, x + 5, y, font, size)
        x += width


def render_pdf(tournament: str, tables: list[Table], *, background=None, box=None) -> bytes:
    """Start each table on a fresh page. Never split one team between pages."""
    if not any(table.rows for table in tables):
        raise ValueError("There are no standings to print.")
    layout = PageLayout(background, box, plain_size=A4, margin=36)
    left, bottom, width, height = layout.box
    output = BytesIO()
    page = Canvas(output, pagesize=layout.size)
    page.setTitle(f"{tournament} - Standings")

    for table in tables:
        for columns in _columns(table, width):
            headings = [_wrap(table.headers[i], w - 10, _BOLD, 9) for i, w in columns]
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
                    cells = [_wrap(table.rows[row][i], w - 10, _REGULAR, 10) for i, w in columns]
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
                        "This table needs more room. Draw a larger box or use plain paper."
                    )
                page.showPage()
    page.save()
    return output.getvalue()
