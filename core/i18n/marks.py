"""Marks a text for translation where it is written; it is looked up where it is shown."""


def pgettext_noop(context: str, text: str) -> str:
    """``text`` itself, in English: Django has ``gettext_noop`` but none with a context."""
    return text
