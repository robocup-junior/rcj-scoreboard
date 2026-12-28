"""The translation files under ``locale/``: collecting the marked texts from the source, keeping
the ``.po`` files in step with them, checking them and compiling them.

All in Python (polib), so neither the Docker image nor a laptop needs GNU gettext.
"""

import ast
import difflib
import hashlib
import os
import re
import tempfile
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import django
import polib
from django.conf import settings
from django.utils.translation import to_locale
from django.utils.translation.template import templatize

ENGLISH = "en"
# Translator comment on every translation no person has looked at yet.
AGENT_MARK = "agent-translated"
# Privacy and consent texts: shown in English until a person approved the translation.
CONSENT = "consent"
DOMAINS = ("django", "djangojs")


class Variant(NamedTuple):
    parent: str  # the language it is another form of
    differs: re.Pattern  # words of the parent that this form never uses


# A second form of a language only holds the texts that read differently in it. The translator
# comment SAME marks the others, which are taken from the parent when compiling.
VARIANTS = {
    "de-formal": Variant("de", re.compile(r"\b(?:Du|Dir|Dich|Dein\w*|Euch|Euer|Eure\w*)\b")),
}
SAME = "same-as-parent"

_SKIP_DIRS = {
    "admin",
    "tests",
    "migrations",
    "node_modules",
    "vendor",
    "staticfiles",
    "locale",
    "__pycache__",
}
_SOURCE_DIRS = ("core", "cabinet", "documents", "inspection", "interviews", "rescue", "soccer")
# The tools themselves talk about gettext calls without making any.
_TOOLS = {"core/i18n/catalogs.py", "core/i18n/scan.py"}

# How many of a function's leading arguments are text, and whether the first is a context.
_FUNCTIONS = {
    "_": (1, False),
    "gettext": (1, False),
    "gettext_lazy": (1, False),
    "gettext_noop": (1, False),
    "ngettext": (2, False),
    "ngettext_lazy": (2, False),
    "pgettext": (2, True),
    "pgettext_lazy": (2, True),
    "pgettext_noop": (2, True),
    "npgettext": (3, True),
    "npgettext_lazy": (3, True),
}
_CALL = re.compile(r"(?<![\w.])(_|n?p?gettext(?:_lazy|_noop)?)\(")
_STRING = re.compile(r"\s*[uU]?(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')", re.DOTALL)
_JS_STRING = re.compile(r"\s*\+?" + _STRING.pattern, re.DOTALL)
_NOTE = re.compile(r"(?:#|//|\{#)\s*Translators:\s*(.*?)\s*(?:#\})?$")
_PLACEHOLDER = re.compile(r"%\(\w+\)[a-z]|%[sd]|\$?\{\w*\}")
_TAG = re.compile(r"</?[a-z][^>]*>")


class NotLiteral(Exception):
    """A gettext call whose text cannot be collected, such as an f-string."""


def collect(text, where, *, script=False):
    """Yield ``(context, singular, plural, note)`` for each gettext call in ``text``."""
    string = _JS_STRING if script else _STRING
    for call in _CALL.finditer(text):
        name = call[1]
        count, has_context = _FUNCTIONS[name]
        position, values = call.end(), []
        while len(values) < count:
            parts = []
            while found := string.match(text, position):
                parts.append(ast.literal_eval(found[1]))
                position = found.end()
            tail = re.compile(r"\s*([,)])").match(text, position)
            if not parts or not tail:
                break
            values.append("".join(parts))
            position = tail.end()
        if len(values) < count:
            line_end = text.find("\n", call.start())
            rest = text[position : line_end if line_end >= position else None]
            # A plain name looks up a text that is marked where it is written; anything else
            # would be looked up but never collected.
            if (
                len(values) == int(has_context and bool(values))
                and not parts
                and re.match(r"\s*(?:[a-zA-Z_][\w.]*\s*[,):=]|$|\w+: )", rest)
            ):
                continue
            line = text.count("\n", 0, call.start()) + 1
            raise NotLiteral(f"{where}:{line}: {name}() needs plain text, got {rest.strip()[:60]}")
        context = values.pop(0) if has_context else None
        above = text[: call.start()].rsplit("\n", 2)
        note = _NOTE.search(above[-2].strip()) if len(above) > 1 else None
        yield context, values[0], (values[1] if len(values) > 1 else None), note[1] if note else ""


def source_files(root=None):
    """Every file that may hold marked texts, as ``(domain, path)``."""
    root = Path(root or settings.BASE_DIR)
    for top in (*_SOURCE_DIRS, "templates", "static/js"):
        for folder, folders, names in os.walk(root / top):
            folders[:] = sorted(set(folders) - _SKIP_DIRS)
            for name in sorted(names):
                if name.endswith((".html", ".txt", ".py")) and not name.startswith("test_"):
                    yield "django", Path(folder, name)
                elif name.endswith(".js"):
                    yield "djangojs", Path(folder, name)


def source_messages(root=None):
    """``{domain: {(context, singular): entry}}`` for the whole repository."""
    root = Path(root or settings.BASE_DIR)
    found = {domain: {} for domain in DOMAINS}
    for domain, path in source_files(root):
        where = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        if where in _TOOLS:
            continue
        if path.suffix in {".html", ".txt"}:
            if not re.search(r"\{%\s*(?:blocktrans|trans)|_\(", text):
                continue
            text = templatize(text, origin=where)
        elif "gettext" not in text:
            continue
        for context, singular, plural, note in collect(text, where, script=domain == "djangojs"):
            entry = found[domain].setdefault(
                (context, singular),
                polib.POEntry(msgctxt=context, msgid=singular, msgid_plural=plural or ""),
            )
            if plural:
                entry.msgid_plural = plural
            if (where, "") not in entry.occurrences:
                entry.occurrences.append((where, ""))
            if note:
                entry.comment = note
    return found


def languages():
    return [code for code, _name in settings.LANGUAGES if code != ENGLISH]


def folder(language, root=None) -> Path:
    base = Path(root or settings.LOCALE_PATHS[0])
    return base / to_locale(language) / "LC_MESSAGES"


def load(path: Path) -> polib.POFile:
    catalog = polib.pofile(str(path), wrapwidth=98)
    for entry in catalog:
        if entry.msgid_plural:  # a form the file leaves out is a missing one
            for n in range(plural_count(catalog)):
                entry.msgstr_plural.setdefault(n, "")
    return catalog


def _new_file(language) -> polib.POFile:
    """An empty catalog with the plural rule Django ships for the language, or for the language
    it is a form of ("de" for "de-formal")."""
    shipped = Path(django.__file__).parent / "conf/locale"
    file = folder(language, shipped) / "django.po"
    if not file.exists():
        file = folder(language.partition("-")[0], shipped) / "django.po"
    rule = load(file).metadata["Plural-Forms"]
    catalog = polib.POFile(wrapwidth=98)
    catalog.metadata = {
        "Language": language,
        "MIME-Version": "1.0",
        "Content-Type": "text/plain; charset=UTF-8",
        "Content-Transfer-Encoding": "8bit",
        "Plural-Forms": rule,
    }
    return catalog


def plural_count(catalog) -> int:
    return int(re.search(r"nplurals\s*=\s*(\d+)", catalog.metadata["Plural-Forms"])[1])


def english_of(entry) -> list[str]:
    """The English text: one, or the singular and the plural."""
    return [entry.msgid, *filter(None, [entry.msgid_plural])]


def is_translated(entry) -> bool:
    if entry.msgid_plural:
        return bool(entry.msgstr_plural) and all(entry.msgstr_plural.values())
    return bool(entry.msgstr)


def is_same(entry) -> bool:
    """Whether a variant takes this text from its parent."""
    return SAME in entry.tcomment.splitlines() and not entry.fuzzy and not is_translated(entry)


def is_agent_made(entry) -> bool:
    return AGENT_MARK in entry.tcomment


def forms_of(entry) -> list[str]:
    """The translation: one text, or one for each plural form."""
    return [entry.msgstr_plural[n] for n in sorted(entry.msgstr_plural)] or [entry.msgstr]


def review_state(entry) -> str:
    """How far a translation is: ``same`` (as its parent's), ``missing``, ``changed`` (its English
    did), ``agent`` (nobody reviewed it yet) or ``reviewed``."""
    if is_same(entry):
        return "same"
    if not is_translated(entry):
        return "missing"
    if entry.fuzzy:
        return "changed"
    return "agent" if is_agent_made(entry) else "reviewed"


def merge(catalog, messages):
    """``catalog`` brought in step with the source. A text whose English changed keeps its old
    translation as a proposal: marked fuzzy with the earlier English, not shown until updated."""
    old = {(e.msgctxt, e.msgid): e for e in catalog if not e.obsolete}
    gone = {key: e for key, e in old.items() if key not in messages and is_translated(e)}
    plurals = plural_count(catalog)
    merged = polib.POFile(wrapwidth=98)
    merged.metadata = catalog.metadata
    for key, source in messages.items():
        entry = polib.POEntry(
            msgctxt=source.msgctxt,
            msgid=source.msgid,
            msgid_plural=source.msgid_plural,
            occurrences=source.occurrences,
            comment=source.comment,
        )
        before = old.get(key)
        if before is None:
            before = _closest(source, gone)
            if before is not None:
                entry.previous_msgid = before.msgid
                entry.previous_msgid_plural = before.msgid_plural or None
        if before is not None:
            entry.tcomment = before.tcomment
            entry.flags = list(before.flags)
            entry.previous_msgid = entry.previous_msgid or before.previous_msgid
            entry.previous_msgid_plural = (
                entry.previous_msgid_plural or before.previous_msgid_plural
            )
            if before.msgid != entry.msgid or before.msgid_plural != entry.msgid_plural:
                entry.flags = ["fuzzy"]
                entry.tcomment = AGENT_MARK
            if entry.msgid_plural:
                entry.msgstr_plural = before.msgstr_plural or dict.fromkeys(
                    range(plurals), before.msgstr
                )
            else:
                entry.msgstr = before.msgstr or before.msgstr_plural.get(plurals - 1, "")
        elif entry.msgid_plural:
            entry.msgstr_plural = dict.fromkeys(range(plurals), "")
        merged.append(entry)
    return merged


def _closest(source, gone):
    same_context = {e.msgid: e for e in gone.values() if e.msgctxt == source.msgctxt}
    close = difflib.get_close_matches(source.msgid, same_context, n=1, cutoff=0.7)
    return same_context[close[0]] if close else None


def _write(path: Path, content: bytes):
    """In one step, so a reader (or a parallel test worker) never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(content)
    Path(file.name).chmod(0o644)
    Path(file.name).replace(path)


def update():
    """Bring every ``.po`` file in step with the source; returns the number of open texts."""
    messages = source_messages()
    still_open = 0
    for language in languages():
        for domain in DOMAINS:
            path = folder(language) / f"{domain}.po"
            catalog = merge(load(path) if path.exists() else _new_file(language), messages[domain])
            _write(path, str(catalog).encode())
            still_open += sum(e.fuzzy or not (is_translated(e) or is_same(e)) for e in catalog)
    return still_open


def lost_placeholders(entry) -> bool:
    """Whether a translation drops or adds a placeholder or a tag of the English text."""

    def parts(text):
        text = text.replace("%%", "")
        # A % that starts no placeholder breaks the formatting of a text that has one.
        stray = _PLACEHOLDER.sub("", text).count("%")
        return Counter(_PLACEHOLDER.findall(text)), Counter(_TAG.findall(text)), stray

    if not entry.msgid_plural:
        return parts(entry.msgstr) != parts(entry.msgid)
    # The form for one may leave the number out, as in "One night".
    allowed = [parts(entry.msgid), parts(entry.msgid_plural)]
    forms = [parts(form) for form in forms_of(entry)]
    return any(form not in allowed for form in forms) or forms[-1] != allowed[1]


def problems(catalog, messages, name, parent=None):
    """Why ``catalog`` does not cover ``messages``, one line per text. ``parent``: for a variant,
    ``(its parent's catalog, the pattern of words it never uses)``."""
    originals = _by_key(parent[0]) if parent else {}
    known = _by_key(catalog)
    for key, source in messages.items():
        entry = known.get(key)
        where = source.occurrences[0][0]
        if entry is None or entry.msgid_plural != source.msgid_plural:
            yield f"{name}: not in the file: {source.msgid!r} ({where})"
        elif parent and any(
            parent[1].search(form)
            for form in _forms(originals.get(key) if is_same(entry) else entry)
        ):
            yield f"{name}: needs its own wording: {source.msgid!r} ({where})"
        elif (parent and is_same(entry)) or (
            key[0] == CONSENT and (entry.fuzzy or not is_translated(entry))
        ):
            continue
        elif entry.fuzzy:
            yield f"{name}: the English changed: {source.msgid!r} ({where})"
        elif not is_translated(entry):
            yield f"{name}: not translated: {source.msgid!r} ({where})"
        elif lost_placeholders(entry):
            yield f"{name}: placeholders or tags differ: {source.msgid!r} ({where})"
    for key in known.keys() - messages.keys():
        yield f"{name}: no longer used: {key[1]!r}"


def _by_key(catalog):
    return {(e.msgctxt, e.msgid): e for e in catalog if not e.obsolete}


def _forms(entry):
    return [] if entry is None else [entry.msgstr, *entry.msgstr_plural.values()]


def check(messages=None):
    messages = messages or source_messages()
    found = []
    for language in languages():
        for domain in DOMAINS:
            path = folder(language) / f"{domain}.po"
            name = f"{language}/{path.name}"
            if path.exists():
                parent = None
                if form := VARIANTS.get(language):
                    parent = load(folder(form.parent) / path.name), form.differs
                found.extend(problems(load(path), messages[domain], name, parent))
            else:
                found.append(f"{name}: the file is missing")
    return found


def apply(reviewed):
    """Take over translations a person reviewed:
    ``{language: [{domain, context, english, was, state, forms}]}``, ``was`` and ``state`` being
    the translation they were shown and its ``review_state``. Returns how many were taken and one
    line for each that was refused."""
    taken, refused = 0, []
    for language, texts in reviewed.items():
        if language not in languages():
            refused.append(f"{language}: not a language of the scoreboard")
            continue
        files = {domain: load(folder(language) / f"{domain}.po") for domain in DOMAINS}
        known = {
            (domain, e.msgctxt, e.msgid): e
            for domain, catalog in files.items()
            for e in catalog
            if not e.obsolete
        }
        changed = set()
        for text in texts:
            entry = known.get((text["domain"], text["context"], text["english"][0]))
            problem = _review(entry, text)
            if problem:
                refused.append(f"{language}: {problem}: {text['english'][0]!r}")
            else:
                changed.add(text["domain"])
                taken += 1
        for domain in changed:
            _write(folder(language) / f"{domain}.po", str(files[domain]).encode())
    return taken, refused


def _review(entry, text):
    """Put a reviewed text into its ``entry``, or say why not and leave it as it was."""
    forms = text["forms"]
    if entry is None or english_of(entry) != text["english"]:
        return "the English changed since"
    read = text["was"], text["state"]
    if (forms_of(entry), review_state(entry)) not in (read, (forms, "reviewed")):
        return "the translation changed since"
    if len(forms) != max(1, len(entry.msgstr_plural)) or not all(form.strip() for form in forms):
        return "a form is missing"
    before = entry.msgstr, entry.msgstr_plural
    if entry.msgid_plural:
        entry.msgstr_plural = dict(enumerate(forms))
    else:
        entry.msgstr = forms[0]
    if lost_placeholders(entry):
        entry.msgstr, entry.msgstr_plural = before
        return "placeholders or tags differ"
    entry.flags = [flag for flag in entry.flags if flag != "fuzzy"]
    entry.previous_msgid = entry.previous_msgid_plural = None
    lines = entry.tcomment.splitlines()
    entry.tcomment = "\n".join(
        line for line in lines if AGENT_MARK not in line and SAME not in line
    )
    return ""


def shown(entry) -> bool:
    """Whether visitors see this translation; otherwise they read the English text."""
    if entry.obsolete or entry.fuzzy or not is_translated(entry) or lost_placeholders(entry):
        return False
    return not (entry.msgctxt == CONSENT and is_agent_made(entry))


def compile_all(root=None, *, only_stale=False):
    """Write the ``.mo`` files Django reads. They are built, never committed."""
    parents = {to_locale(code): to_locale(form.parent) for code, form in VARIANTS.items()}
    for source in sorted(Path(root or settings.LOCALE_PATHS[0]).glob("*/LC_MESSAGES/*.po")):
        target = source.with_suffix(".mo")
        locale = source.parent.parent
        parent = (
            locale.with_name(parents.get(locale.name, locale.name)) / "LC_MESSAGES" / source.name
        )
        changed = max(source.stat().st_mtime, parent.stat().st_mtime)
        if only_stale and target.exists() and target.stat().st_mtime >= changed:
            continue
        catalog = load(source)
        ready = polib.POFile()
        ready.metadata = catalog.metadata
        if parent != source:
            originals = _by_key(load(parent))
            catalog = [originals.get((e.msgctxt, e.msgid), e) if is_same(e) else e for e in catalog]
        ready.extend(entry for entry in catalog if shown(entry))
        _write(target, ready.to_binary())


@lru_cache
def script_version(language) -> str:
    """Changes with the texts; "" for a language that has no texts for scripts yet."""
    compiled = folder(language) / "djangojs.mo"
    if not compiled.exists():
        return ""
    return hashlib.sha256(compiled.read_bytes()).hexdigest()[:12]
