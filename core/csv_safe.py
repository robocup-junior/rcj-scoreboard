"""Spreadsheet-safe cells for every CSV the app hands out."""

import re

# A cell starting with one of these is run as a formula by Excel, LibreOffice and Sheets. Text
# that already has apostrophes in front of one gets another, so that taking one off is exact.
_NEEDS_GUARD = re.compile(r"'*[=+\-@\t\r]")
_GUARDED = re.compile(r"'+[=+\-@\t\r]")


def csv_safe(value) -> str:
    """Stop spreadsheets from running user-typed names that start like formulas.

    The leading apostrophe makes the cell plain text. Apply it to every cell that is not
    a literal of the app's own.
    """
    text = "" if value is None else str(value)
    return "'" + text if _NEEDS_GUARD.match(text) else text


def csv_unsafe(value: str) -> str:
    """Undo ``csv_safe`` on a cell read back from a file handed out by the app.

    A template cell the app guarded comes back with its apostrophe, which would stop a
    league or event named ``-Line`` from matching. Cells that never had one are unchanged.
    """
    return value[1:] if _GUARDED.match(value) else value
