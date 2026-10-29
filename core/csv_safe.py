"""Spreadsheet-safe cells for every CSV the app hands out."""

# A cell starting with one of these is run as a formula by Excel, LibreOffice and Sheets.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value) -> str:
    """Stop spreadsheets from running user-typed names that start like formulas.

    The leading apostrophe makes the cell plain text. Apply it to every cell that is not
    a literal of the app's own.
    """
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in _FORMULA_PREFIXES else text


def csv_unsafe(value: str) -> str:
    """Undo ``csv_safe`` on a cell read back from a file handed out by the app.

    A template cell the app guarded comes back with its apostrophe, which would stop a
    league or event named ``-Line`` from matching. Cells that never had one are unchanged.
    """
    if value[:1] == "'" and value[1:2] in _FORMULA_PREFIXES:
        return value[1:]
    return value
