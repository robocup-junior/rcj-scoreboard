"""Text on ReportLab pages: the embedded Source Sans Pro, with the standard Asian PDF fonts for
the CJK characters it lacks, so a name prints the same on every computer. Distances are in PDF
points."""

from itertools import groupby
from unicodedata import normalize

from font_source_sans_pro import font_files_ttf
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont

REGULAR = "SourceSansPro"
BOLD = "SourceSansProBold"
for _face in (REGULAR, BOLD):
    pdfmetrics.registerFont(TTFont(_face, font_files_ttf[_face]))
for _face in ("STSong-Light", "HYSMyeongJo-Medium", "HeiseiKakuGo-W5"):
    pdfmetrics.registerFont(UnicodeCIDFont(_face))

# The standard PDF typefaces only cover WinAnsi (cp1252); characters outside it print in the
# embedded face of the same weight.
_EMBEDDED = {
    "Helvetica": REGULAR,
    "Helvetica-Bold": BOLD,
    "Times-Roman": REGULAR,
    "Times-Bold": BOLD,
    "Courier": REGULAR,
    "Courier-Bold": BOLD,
}


def runs(text, font):
    """``(face, text)`` pieces: the CJK ones in a standard Asian font, characters a standard
    typeface lacks in the embedded face, the rest in ``font``."""
    embedded = _EMBEDDED.get(font)

    def face(char):
        code = ord(char)
        if 0xAC00 <= code <= 0xD7AF:  # Hangul
            return "HYSMyeongJo-Medium"
        if 0x3040 <= code <= 0x30FF:  # Hiragana and Katakana
            return "HeiseiKakuGo-W5"
        if 0x3400 <= code <= 0x9FFF or 0x3000 <= code <= 0x303F:  # Han and punctuation
            return "STSong-Light"
        if embedded and not char.isascii():
            try:
                char.encode("cp1252")
            except UnicodeEncodeError:
                return embedded
        return font

    for name, chars in groupby(text, key=face):
        yield name, "".join(chars)


def measure(text, font, size):
    return sum(pdfmetrics.stringWidth(run, face, size) for face, run in runs(text, font))


def wrap(text, width, font, size):
    """Wrap at word boundaries where possible, and inside a word too long for a line."""
    result = []
    line = ""
    for word in normalize("NFC", str(text)).split():
        candidate = f"{line} {word}" if line else word
        if measure(candidate, font, size) <= width:
            line = candidate
            continue
        if line:
            result.append(line)
        line = ""
        for char in word:
            if line and measure(line + char, font, size) > width:
                result.append(line)
                line = ""
            line += char
    return [*result, line] if line or not result else result


def fit(text, width, font, size):
    """``text`` on one line of ``width``, cut with an ellipsis when it is longer."""
    text = normalize("NFC", " ".join(str(text).split()))
    if measure(text, font, size) <= width:
        return text
    while text and measure(text + "…", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def draw(canvas, text, x, y, font, size, *, centre=False):
    """Draw one line with its baseline at ``y``, starting at ``x`` (or centred on it)."""
    if centre:
        x -= measure(text, font, size) / 2
    for face, run in runs(text, font):
        canvas.setFont(face, size)
        canvas.drawString(x, y, run)
        x += pdfmetrics.stringWidth(run, face, size)
