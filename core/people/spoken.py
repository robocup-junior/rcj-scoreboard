"""The languages a person speaks: stored as codes ("en, de"), shown by their names.

The codes and names are Django's own list, so every language the site is translated into has the
names already. A stored English name of the list, from before it stored codes, is read as its
code; a name that is not in the list is kept as typed.
"""

import unicodedata

from django.conf import global_settings
from django.utils.text import capfirst
from django.utils.translation import gettext

_ENGLISH_NAMES = {code: str(name) for code, name in global_settings.LANGUAGES}
_CODES = {name: code for code, name in _ENGLISH_NAMES.items()}
_ORDER = {code: position for position, code in enumerate(_ENGLISH_NAMES)}


def as_codes(entries) -> list[str]:
    """``entries`` with every English name of the list as its code."""
    return [_CODES.get(entry, entry) for entry in entries]


def split_languages(value: str) -> list[str]:
    """The entries of a stored ``languages`` value: codes, and names that are not in the list."""
    return as_codes(entry.strip() for entry in (value or "").split(",") if entry.strip())


def join_languages(entries) -> str:
    """How ``entries`` are stored: codes in one fixed order, whatever language the form was
    shown in, then the names that are not in the list."""
    known = len(_ORDER)
    return ", ".join(sorted(dict.fromkeys(entries), key=lambda entry: _ORDER.get(entry, known)))


def language_name(entry: str) -> str:
    """A stored entry in the active language."""
    name = _ENGLISH_NAMES.get(entry)
    return capfirst(gettext(name)) if name else entry


def language_names(value: str) -> str:
    """A stored ``languages`` value as people read it."""
    return ", ".join(language_name(entry) for entry in split_languages(value))


def language_choices() -> list[tuple[str, str]]:
    """Every language, by its name in the active language."""
    choices = [(code, language_name(code)) for code in _ENGLISH_NAMES]
    return sorted(choices, key=lambda choice: _sort_key(choice[1]))


def _sort_key(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.casefold())
    return "".join(letter for letter in plain if not unicodedata.combining(letter))
