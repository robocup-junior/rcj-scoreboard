"""Pytest plugin: tags each translatable text on the translated pages with an invisible number and
saves the pages the tests open. ``pictures.py`` finds the numbers in a browser again.

The tests themselves see the page without the tags. Loaded with ``-p marking`` by ``__main__.py``.
"""

import hashlib
import html as markup
import json
import os
import re
from contextvars import ContextVar
from pathlib import Path

import pytest
from django.forms.utils import ErrorList
from django.utils.safestring import SafeData, mark_safe

# Characters that take no space on the page: start, end, and the bits 0 and 1.
START, END, BITS = "\u2063", "\u2064", "\u2061\u2062"
_TAGS = re.compile(f"{START}[{BITS}]+{START}|{END}")
_IN_JSON = re.compile(r"\\u206[1-4]")
_TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL)

_on_translated_page = ContextVar("on_translated_page", default=False)


def tagged(text, number):
    bits = f"{number:b}".translate({ord("0"): BITS[0], ord("1"): BITS[1]})
    return f"{START}{bits}{START}{text}{END}"


def without_tags(html):
    return _IN_JSON.sub("", _TAGS.sub("", html))


def numbers_in(html):
    """The numbers of the texts in ``html``, each once."""
    found = re.findall(f"{START}([{BITS}]+){START}", html)
    return sorted({int("".join(str(BITS.index(bit)) for bit in tag), 2) for tag in found})


def text_keys():
    """Every translatable text as ``(domain, context, English)``; its place is its number."""
    from core.i18n import catalogs

    messages = catalogs.source_messages()
    return [(domain, *key) for domain in catalogs.DOMAINS for key in messages[domain]]


def _tagging(lookup, numbers, context, english):
    """``lookup`` with its result tagged; ``context`` and ``english`` say where in its arguments
    those stand."""

    def wrapped(*args):
        result = lookup(*args)
        key = ("django", args[context] if context is not None else None, args[english])
        if key not in numbers or not _on_translated_page.get():
            return result
        text = tagged(result, numbers[key])
        return mark_safe(text) if isinstance(result, SafeData) else text

    return wrapped


@pytest.fixture(scope="session", autouse=True)
def _tag_and_save_pages():
    from django.utils import translation

    from core.forms import consent
    from core.i18n.choice import LanguageMiddleware

    folder = Path(os.environ["TRANSLATION_PAGES"])
    numbers = {key: number for number, key in enumerate(text_keys())}
    enter, call = LanguageMiddleware.process_view, LanguageMiddleware.__call__

    def process_view(self, request, view, args, kwargs):
        enter(self, request, view, args, kwargs)
        _on_translated_page.set(getattr(request, "translated_page", False))

    def answer(self, request):
        before = _on_translated_page.set(False)
        try:
            response = call(self, request)
        finally:
            _on_translated_page.reset(before)
        if getattr(request, "translated_page", False) and not response.streaming:
            _save_and_clean(folder, request, response)
        return response

    lookups = translation._trans
    text_token = consent.text_token
    with pytest.MonkeyPatch.context() as patch:
        # The tick names the words the page showed: the ones without tags, which the tests post.
        patch.setattr(consent, "text_token", lambda text: text_token(without_tags(text)))
        # Tests compare a form's errors, which keep the tags the page shows them with.
        plain = lambda errors: [without_tags(str(error)) for error in errors]  # noqa: E731
        patch.setattr(ErrorList, "__eq__", lambda self, other: plain(self) == list(other))
        patch.setattr(ErrorList, "__contains__", lambda self, item: item in plain(self))
        patch.setattr(LanguageMiddleware, "process_view", process_view)
        patch.setattr(LanguageMiddleware, "__call__", answer)
        for name, context, english in (
            ("gettext", None, 0),
            ("ngettext", None, 0),
            ("pgettext", 0, 1),
            ("npgettext", 0, 1),
        ):
            wrapped = _tagging(getattr(lookups, name), numbers, context, english)
            patch.setattr(lookups, name, wrapped)
        yield


def _save_and_clean(folder, request, response):
    html = response.content.decode(response.charset, errors="replace")
    shown = without_tags(html)
    if shown == html:
        return
    response.content = shown
    if response.has_header("Content-Length"):
        response["Content-Length"] = str(len(response.content))
    title = _TITLE.search(html)
    if not title:
        return  # a part of a page
    numbers = numbers_in(html)
    kind = [request.resolver_match.view_name, response.status_code, numbers_in(title[1])]
    # Tests open the same page over and over; one copy per set of texts is enough.
    name = hashlib.sha256(json.dumps([kind, numbers]).encode()).hexdigest()[:20]
    target = folder / f"{name}.json"
    if target.exists():
        return
    page = {
        "place": kind,
        "title": " ".join(markup.unescape(without_tags(title[1])).split()),
        "path": request.path,
        "texts": numbers,
        "html": html,
    }
    part = target.with_suffix(f".{os.getpid()}")
    part.write_text(json.dumps(page), encoding="utf-8")
    part.replace(target)
