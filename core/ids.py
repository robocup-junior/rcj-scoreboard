"""Parsing of ids that arrive as text (posted forms, query strings)."""


def parse_pk(value) -> int | None:
    """``value`` as a positive-size database id, or None when it is not plain ASCII digits.

    ``str.isdigit()`` is true for "²" and other non-ASCII digits, which ``int()`` and the ORM
    reject with a ValueError (a 500); this accepts only 0-9, and at most 18 of them.
    """
    text = str(value).strip() if value is not None else ""
    if text and text.isascii() and text.isdecimal() and len(text) < 19:
        return int(text)
    return None


def parse_pks(values) -> list[int]:
    """The ids among ``values``, in their order; anything ``parse_pk`` refuses is left out."""
    return [pk for value in values if (pk := parse_pk(value)) is not None]
