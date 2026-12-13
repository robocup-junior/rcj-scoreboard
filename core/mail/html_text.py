"""Plain-text alternative derived from an HTML mail body (stdlib only).

``html_to_text`` keeps what a reader needs from a simple host-authored email:
paragraphs and line breaks stay as line breaks, list items get a dash, and a
link becomes a bracketed reference, ``text [1]``, with the list of addresses
(``[1] url``) at the end; a link to the same address keeps its number. A link
whose text already is the URL stays just the URL. Script and style content is
dropped. Entities are unescaped.
"""

import re
from html.parser import HTMLParser

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol"}
_SKIP_TAGS = {"script", "style", "head", "title"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._href: str | None = None
        self._link_text: list[str] = []
        #: The referenced addresses, in the order of their numbers.
        self.links: list[str] = []

    def _emit(self, text: str) -> None:
        if self._href is not None:
            self._link_text.append(text)
        else:
            self.parts.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "br":
            self._emit("\n")
        elif tag == "li":
            self._emit("\n- ")
        elif tag in _BLOCK_TAGS:
            self._emit("\n\n")
        elif tag == "a":
            if self._href is not None:  # a nested <a> (invalid HTML): close the outer one first
                self.handle_endtag("a")
                self.parts.append(" ")
            href = dict(attrs).get("href") or ""
            self._href = href.strip()
            self._link_text = []

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag == "a" and self._href is not None:
            text = " ".join("".join(self._link_text).split())
            href = self._href
            bare = href.removeprefix("mailto:")
            if not href or bare == text or href.startswith("#"):
                out = text or href
            elif not text:
                out = href
            else:
                if href not in self.links:
                    self.links.append(href)
                out = f"{text} [{self.links.index(href) + 1}]"
            self._href = None
            self._link_text = []
            self.parts.append(out)
        elif tag in _BLOCK_TAGS:
            self._emit("\n\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        # Source newlines are formatting, not content: collapse runs of whitespace to one
        # space, keeping a boundary space so "Hello <b>x</b>" does not glue words together.
        self._emit(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    """Return a plain-text version of ``html`` with paragraphs, breaks and numbered links."""
    if not html:
        return ""
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    text = "".join(extractor.parts)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    text = text.strip()
    if extractor.links:
        text += "\n\n" + "\n".join(f"[{n}] {url}" for n, url in enumerate(extractor.links, 1))
    return text
