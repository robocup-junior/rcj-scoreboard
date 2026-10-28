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
