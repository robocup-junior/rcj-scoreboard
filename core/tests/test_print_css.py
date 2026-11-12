"""Print stylesheet: schedule and standings print as plain tables without the app chrome."""

import pathlib
import re

from django.contrib.staticfiles import finders

CSS = pathlib.Path(finders.find("css/rcj-theme.css")).read_text()


def print_block():
    start = CSS.index("@media print {")
    depth = 0
    for i in range(start, len(CSS)):
        if CSS[i] == "{":
            depth += 1
        elif CSS[i] == "}":
            depth -= 1
            if depth == 0:
                return CSS[start : i + 1]
    raise AssertionError("unterminated @media print block")


def rule(block, selector):
    """The declarations of the first rule whose selector list includes ``selector``."""
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.DOTALL)
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", block):
        if selector in (part.strip() for part in selectors.split(",")):
            return body
    raise AssertionError(f"no print rule for {selector!r}")


def test_app_chrome_is_hidden():
    block = print_block()
    for selector in (".topbar", ".sidebar", ".site-footer", ".main-head-actions"):
        assert "display: none" in rule(block, selector), selector


def test_rows_do_not_split_across_pages_and_headers_repeat():
    block = print_block()
    assert "page-break-inside: avoid" in rule(block, ".table tr")
    assert "break-inside: avoid" in rule(block, ".table tr")
    assert "table-header-group" in rule(block, ".table thead")


def test_scrolling_wrappers_are_unclipped():
    body = rule(print_block(), ".table-wrap")
    assert "overflow: visible" in body


def test_mobile_card_layouts_are_screen_only():
    # A portrait page is narrower than 760px, so an unscoped query would print phone cards.
    assert not re.search(r"@media\s*\(max-width:\s*760px\)", CSS)
    assert re.search(r"@media screen and \(max-width: 760px\)", CSS)
