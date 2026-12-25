"""The browser-test infrastructure itself: screenshots, markers, console-error check."""

import pytest


@pytest.mark.console_errors_ok("the test logs an error on purpose")
def test_console_errors_are_collected(page):
    page.set_content("<script>console.error('boom')</script>")
    assert page.console_errors == ["boom"]
