"""The texts organizers write in several languages: role names, descriptions, notices and so on.

A model's own field holds the text in the tournament's main language, which is also the one
everything else uses (imports, unique names, exports). Its ``translations`` hold the other
languages::

    {"de": {"name": {"text": "Aufbau", "source": "Setup crew"}}}

``source`` is the main text the translation was made from. Once the main text differs from it the
translation is out of date, and readers get the main text until someone updates the translation or
confirms that it still fits.
"""

from django.conf import settings
from django.utils.translation import get_language

from core.i18n.catalogs import VARIANTS

#: A qualification's level has no field of its own: ``level:<its name>``.
LEVEL = "level:"


def main_language(tournament) -> str:
    code = tournament.main_language
    return code if code in dict(settings.LANGUAGES) else settings.LANGUAGE_CODE


def other_languages(tournament) -> list[str]:
    """The languages ``tournament`` writes in besides its main one, in the order of the settings."""
    main, written = main_language(tournament), tournament.other_languages
    return [code for code, _name in settings.LANGUAGES if code in written and code != main]


def readable(tournament, language: str) -> list[str]:
    """The languages of ``tournament`` for a reader of ``language``, best first: their own, then
    another form of it (informal for formal German), then the main one."""
    main = main_language(tournament)
    base = VARIANTS[language].parent if language in VARIANTS else language
    forms = [language, base, *(code for code, form in VARIANTS.items() if form.parent == base)]
    offered = {main, *other_languages(tournament)}
    found = [code for code in dict.fromkeys(forms) if code in offered]
    return [*found[: found.index(main)], main] if main in found else [*found, main]


def main_text(obj, field: str) -> str:
    return field.removeprefix(LEVEL) if field.startswith(LEVEL) else getattr(obj, field)


def entry(obj, language: str, field: str) -> dict:
    """``{"text", "source"}`` as stored, or an empty dict."""
    return obj.translations.get(language, {}).get(field, {})


def same_text(one: str, other: str) -> bool:
    """Browsers post line breaks their own way, which is no change to the text."""
    return one.replace("\r\n", "\n") == other.replace("\r\n", "\n")


def is_current(obj, language: str, field: str) -> bool:
    found = entry(obj, language, field)
    return bool(found) and same_text(found["source"], main_text(obj, field))


def shown_language(obj, field: str, tournament=None) -> str:
    """The language of the up-to-date translation the reader gets, or "" for the main text. Pass
    the ``tournament`` where ``obj`` came without it, which would cost a query for each object."""
    *others, _main = readable(tournament or obj.tournament, get_language())
    return next((code for code in others if is_current(obj, code, field)), "")


def for_reader(obj, field: str, tournament=None) -> dict:
    """The first :func:`entry` in a language of the reader, out of date or not; empty where the
    tournament wrote none."""
    *others, _main = readable(tournament or obj.tournament, get_language())
    return next((found for code in others if (found := entry(obj, code, field))), {})


def translated(obj, field: str, tournament=None) -> str:
    """The up-to-date translation for the reader, or "" when they get the main text."""
    language = shown_language(obj, field, tournament)
    return entry(obj, language, field)["text"] if language else ""


def shown(obj, field: str, tournament=None) -> str:
    """What the reader sees for ``field``: their language, else the main text."""
    return translated(obj, field, tournament) or main_text(obj, field)


def put(translations: dict, language: str, field: str, text: str, source: str) -> None:
    """Store one translation in ``translations``; an empty ``text`` removes it."""
    texts = translations.get(language, {})
    if text:
        translations[language] = {**texts, field: {"text": text, "source": source}}
        return
    texts.pop(field, None)
    if not texts:
        translations.pop(language, None)
