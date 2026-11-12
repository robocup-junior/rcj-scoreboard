"""The browser-test infrastructure itself: screenshots, markers, console-error check."""

import struct

import pytest


def _png_size(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


@pytest.mark.ledger("PR-01", "DW7-L13", "DW7-L59")
def test_screenshot_fixture_writes_2x_png(page, screenshot):
    page.set_content("<h1>Screenshot fixture</h1>")
    path = screenshot("CK-INFRA-01")
    assert path.name == "CK-INFRA-01.png"
    assert path.parent.name == "artifacts"
    viewport = page.viewport_size
    assert _png_size(path) == (viewport["width"] * 2, viewport["height"] * 2)
    with pytest.raises(ValueError):
        screenshot("not-a-checklist-id")


@pytest.mark.console_errors_ok("the test logs an error on purpose")
def test_console_errors_are_collected(page):
    page.set_content("<script>console.error('boom')</script>")
    assert page.console_errors == ["boom"]
