"""No glossary-banned word in user-facing text (W3-R1, WD-05).

``docs/GLOSSARY.md`` is the source: every backticked word or phrase in a "Banned" cell is
banned, as are the retired words of WD-01 listed in that table. Two checks:

* ``test_no_banned_word_in_sources`` scans the sources a user can read through, and reports
  every hit as ``file:line``:
  - template text and the user-facing attributes (title, placeholder, aria-label, alt,
    data-confirm, ...) of ``templates/**`` (not ``templates/rescue/**``), plus string
    literals passed to ``include ... with`` and printed in ``{{ }}``;
  - string constants of ``core/**/*.py`` and ``soccer/**/*.py`` (not tests, migrations or
    docstrings), so labels, help texts, messages and returned warning texts are all covered;
  - string literals in ``static/js/*.js``;
  - every string value of ``core/setup/setup_templates/*.json``.
* ``test_no_banned_word_in_rendered_pages`` renders about 25 pages as a host and checks
  the HTML text nodes and the same user-facing attributes.

``ALLOWED`` is the only exemption: a pattern (a regular expression, case-insensitive) removed
from the text before matching, only in the files (or rendered pages, ``page:<url name>``) its
globs name, with the reason. Each entry is a word in a sense the rulings do not cover, never a
calendar entry, a message or a whole tournament. Growing it needs the user's OK, as for
``UNAUDITED``.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.urls import reverse

ROOT = Path(__file__).resolve().parents[2]
GLOSSARY = ROOT / "docs" / "GLOSSARY.md"

# (pattern, globs) -> reason. Needs the user's OK to grow. "Event category" is no longer here:
# it is "Calendar item category" now (TERMINOLOGY-RULINGS, 2026-11-07).
ALLOWED: dict[tuple[str, tuple[str, ...]], str] = {
    (r"audit event", ("core/activity/tags.py",)): (
        "an audit-log marker in a developer error, not a calendar item"
    ),
    (
        r"^\s*Event\s*$|Event: any|Any event|Named events",
        (
            "templates/activity/_filter_controls.html",
            "core/views/activity.py",
            "page:tournament:activity",
        ),
    ): "the Activity log's filter by audit action / named audit event, not calendar items",
    (r"\bevents?\b", ("templates/mail/detail.html",)): (
        "the delivery events of one e-mail (sent, delivered, bounced), not calendar items"
    ),
    (r"Rewrite links", ("core/views/outgoing_mails.py",)): (
        "the confirmation of the backlogged action; RUL-26 removed its button, the view stays"
    ),
    (r"RoboCup and related events", ("core/people/consent.py",)): (
        'the owner\'s words for the "Notify me" box (#692, owner OK): RoboCup and other '
        "volunteering events beyond one tournament, not calendar items"
    ),
}

USER_ATTRS = {
    "title",
    "placeholder",
    "aria-label",
    "alt",
    "label",
    "data-confirm",
    "data-tooltip",
    "data-title",
    "data-bs-title",
    "data-bs-content",
    "data-empty-text",
}


OPEN_GLOB = (
    "open-templates"  # `word`@open-templates: only on templates a non-staff caller can reach
)


@dataclass(frozen=True)
class Banned:
    phrase: str
    glob: str | None
    term: str

    @property
    def regex(self) -> re.Pattern[str]:
        body = re.escape(self.phrase).replace(r"\ ", r"\s+")
        return re.compile(rf"(?<![\w-]){body}(?![\w-])", re.IGNORECASE)


_ITEM = re.compile(r"`([^`]+)`(?:@(\S+?))?(?=\s*(?:,|$))")


def load_banned() -> list[Banned]:
    banned: list[Banned] = []
    for line in GLOSSARY.read_text(encoding="utf-8").splitlines():
        cells = (
            [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("|") else []
        )
        if len(cells) != 4 or cells[0] in ("Term", "") or set(cells[0]) <= set("-"):
            continue
        for phrase, glob in _ITEM.findall(cells[2]):
            banned.append(Banned(phrase, glob or None, cells[0]))
    return banned


def _clean(text: str, relpath: str) -> str:
    for pattern, globs in ALLOWED:
        if any(fnmatch.fnmatch(relpath, glob) for glob in globs):
            text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return text


_PLACEHOLDER = re.compile(r"%\(\w+\)s")  # its name is for translators, not for readers


def hits_in(text: str, relpath: str, banned: list[Banned]) -> list[str]:
    """The banned words found in one piece of text, as ``word (term)``."""
    text = _PLACEHOLDER.sub(" ", _clean(text, relpath))
    found = []
    for b in banned:
        if b.glob == OPEN_GLOB:
            if relpath not in open_templates():
                continue
        elif b.glob and not fnmatch.fnmatch(relpath, b.glob):
            continue
        if b.regex.search(text):
            found.append(f"{b.phrase!r} (glossary: {b.term})")
    return found


def _identifier_like(s: str) -> bool:
    """URL names, paths, dict keys, CSS classes, ids: not text a person reads."""
    if not s.strip() or not re.search(r"[A-Za-z]", s):
        return True
    if re.fullmatch(r"[\w.:/#?=&%@\-\[\]{}*+<>^$()|\\]+", s):
        # A single capitalised word may be a label ("Materials"); anything else is a name.
        return not re.fullmatch(r"[A-Z][a-z]+", s)
    return False


# ------------------------------------------------- templates open to teams and the public


_GATED_FUNCTION_HINTS = re.compile(
    r"required_caps|PermissionDenied|login_required|user_passes_test|\.can\(|has_cap|is_superuser"
)


def _is_gated(view) -> bool:
    """A class view that only staff can pass: a capability, a role or a region-admin check."""
    from core.mixins import (
        CapabilityRequiredMixin,
        LoginRequiredVisibleMixin,
        RegionAdminRequiredMixin,
        RoleRequiredMixin,
    )

    mro = view.__mro__
    if CapabilityRequiredMixin in mro or RegionAdminRequiredMixin in mro:
        return True
    return RoleRequiredMixin in mro and LoginRequiredVisibleMixin not in mro


def _view_templates(view, callback) -> set[str]:
    import inspect

    sources = []
    try:
        if view is not None:
            sources += [
                inspect.getsource(c)
                for c in view.__mro__
                if c.__module__.split(".")[0] in ("core", "soccer")
            ]
        else:
            sources.append(inspect.getsource(callback))
    except OSError, TypeError:
        pass
    return {t for src in sources for t in re.findall(r"""["']([\w/]+\.html)["']""", src)}


_INCLUDE = re.compile(r"""\{%\s*include\s+["']([^"']+)["']""")


def _closure(names: set[str]) -> set[str]:
    """The templates, plus every partial they ``include`` (layouts they ``extends`` are shared by
    all pages and say nothing about who reads a page, so they are not followed)."""
    seen: set[str] = set()
    todo = list(names)
    while todo:
        name = todo.pop()
        path = ROOT / "templates" / name
        if name in seen or not path.exists():
            continue
        seen.add(name)
        todo.extend(_INCLUDE.findall(path.read_text(encoding="utf-8")))
    return seen


_OPEN: set[str] | None = None


def open_templates() -> set[str]:
    """Repo-relative paths of the templates that views without a staff gate render.

    Derived from the URL resolver: every route whose class view lacks a capability / role /
    region-admin mixin (public pages, token pages, any-signed-in pages, inline-gated views) or whose
    function view shows no gate. Rescue templates are out of scope (checked by nobody here).
    """
    global _OPEN
    if _OPEN is None:
        from django.urls import URLPattern, URLResolver, get_resolver

        names: set[str] = set()

        def walk(patterns):
            for entry in patterns:
                if isinstance(entry, URLResolver):
                    walk(entry.url_patterns)
                elif isinstance(entry, URLPattern):
                    view = getattr(entry.callback, "view_class", None)
                    if view is not None and _is_gated(view):
                        continue
                    if view is None:
                        import inspect

                        try:
                            if _GATED_FUNCTION_HINTS.search(inspect.getsource(entry.callback)):
                                continue
                        except OSError, TypeError:
                            pass
                    names.update(_view_templates(view, entry.callback))

        walk(get_resolver().url_patterns)
        _OPEN = {f"templates/{n}" for n in _closure(names) if not n.startswith(("rescue/", "base"))}
    return _OPEN


# --------------------------------------------------------------------------- sources


def _blank(match: re.Match[str]) -> str:
    """Replace a span by spaces, keeping the newlines, so line numbers survive."""
    return re.sub(r"[^\n]", " ", match.group(0))


_TAG_QUOTED = re.compile(r"""\{%\s*(include|firstof|trans|translate|blocktrans)\b(.*?)%\}""", re.S)
_STR_LIT = re.compile(r"""(["'])((?:\\.|(?!\1).)*)\1""", re.S)


def template_texts(path: Path) -> list[tuple[int, str]]:
    """(line, text) pairs a visitor can read from one template source."""
    src = path.read_text(encoding="utf-8")
    texts: list[tuple[int, str]] = []

    def at(pos: int) -> int:
        return src.count("\n", 0, pos) + 1

    # String literals handed to includes or printed by variables are shown to people.
    for m in _TAG_QUOTED.finditer(src):
        args = re.sub(r"\bcontext\s+([\"']).*?\1", "", m.group(2))  # for translators
        if m.group(1) == "include":
            args = args.split(" with ", 1)[1] if " with " in args else ""
        for lit in _STR_LIT.finditer(args):
            texts.append((at(m.start()), lit.group(2)))
    for m in re.finditer(r"\{\{(.*?)\}\}", src, re.S):
        for lit in _STR_LIT.finditer(m.group(1)):
            if not _identifier_like(lit.group(2)):
                texts.append((at(m.start()), lit.group(2)))

    body = re.sub(r"\{#.*?#\}", _blank, src, flags=re.S)
    body = re.sub(r"\{%\s*comment\b.*?\{%\s*endcomment\s*%\}", _blank, body, flags=re.S)
    body = re.sub(r"\{%.*?%\}", _blank, body, flags=re.S)
    body = re.sub(r"\{\{.*?\}\}", _blank, body, flags=re.S)
    body = re.sub(r"<!--.*?-->", _blank, body, flags=re.S)
    for m in re.finditer(r"<script\b[^>]*>(.*?)</script>", body, re.S):
        texts.extend((at(m.start(1)) - 1 + n, s) for n, s in js_strings(m.group(1)))
    body = re.sub(r"<script\b[^>]*>.*?</script>", _blank, body, flags=re.S)
    body = re.sub(r"<style\b[^>]*>.*?</style>", _blank, body, flags=re.S)

    parser = _TextCollector()
    parser.feed(body)
    texts.extend(parser.texts)
    return texts


class _TextCollector(HTMLParser):
    """Text nodes and user-facing attribute values, with line numbers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in USER_ATTRS and value and not _identifier_like(value):
                self.texts.append((self.getpos()[0], value))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if data.strip():
            self.texts.append((self.getpos()[0], data))


_JS_TOKEN = re.compile(
    r"""//[^\n]*|/\*.*?\*/|(?P<s>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)""",
    re.S,
)


def js_strings(src: str) -> list[tuple[int, str]]:
    out = []
    for m in _JS_TOKEN.finditer(src):
        lit = m.group("s")
        if lit is None:
            continue
        text = lit[1:-1]
        if not _identifier_like(text):
            out.append((src.count("\n", 0, m.start()) + 1, text))
    return out


def _doc_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


_NON_TEXT_CALLS = {
    "getLogger",
    "debug",
    "info",
    "warning",
    "error",
    "exception",
    "critical",
    "reverse",
    "redirect",
    "getattr",
    "setattr",
    "hasattr",
}


def python_strings(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = _doc_nodes(tree)
    # Logger and URL-name arguments are not shown to people (messages.* is: not listed here).
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            owner = getattr(getattr(func, "value", None), "id", "")
            if name.startswith(("pgettext", "npgettext")):  # the context is for translators
                skip.add(id(node.args[0]))
            if name == "pgettext_noop" and path.name == "kinds.py":  # the models' own names
                skip.update(id(arg) for arg in node.args)
            if name in _NON_TEXT_CALLS and owner != "messages":
                for arg in ast.walk(node):
                    if isinstance(arg, ast.Constant):
                        skip.add(id(arg))
    out = []
    for node in ast.walk(tree):
        is_text = (
            isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
        )
        if is_text and not _identifier_like(node.value):
            out.append((node.lineno, node.value))
    return out


def json_strings(path: Path) -> list[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[tuple[int, str]] = []

    def walk(value):
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and not _identifier_like(value):
            needle = json.dumps(value, ensure_ascii=False)
            line = next((i + 1 for i, ln in enumerate(lines) if needle in ln), 1)
            out.append((line, value))

    walk(json.loads("\n".join(lines)))
    return out


def source_files() -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for p in sorted((ROOT / "templates").rglob("*.html")):
        if "rescue" not in p.relative_to(ROOT / "templates").parts:
            files.append((p, "template"))
    for app in ("core", "soccer"):
        for p in sorted((ROOT / app).rglob("*.py")):
            rel = p.relative_to(ROOT).parts
            if (
                "tests" in rel
                or "migrations" in rel
                or "management" in rel
                or p.name.startswith("test_")
                or p.name == "conftest.py"
            ):
                continue
            files.append((p, "python"))
    for p in sorted((ROOT / "static" / "js").glob("*.js")):
        if not p.name.endswith(".min.js") and not p.name.startswith("rescue_"):  # Rescue-only
            files.append((p, "js"))
    templates = sorted((ROOT / "core" / "setup" / "setup_templates").glob("*.json"))
    assert templates, "no setup template JSON found: has the directory moved?"
    files += [(p, "json") for p in templates]
    return files


_EXTRACT = {
    "template": template_texts,
    "python": python_strings,
    "js": lambda p: js_strings(p.read_text(encoding="utf-8")),
    "json": json_strings,
}


def scan_sources(banned: list[Banned]) -> list[str]:
    problems = []
    for path, kind in source_files():
        rel = str(path.relative_to(ROOT))
        for line, text in _EXTRACT[kind](path):
            for found in hits_in(text, rel, banned):
                snippet = " ".join(text.split())[:90]
                problems.append(f"{rel}:{line}: {found}: {snippet!r}")
    return sorted(set(problems))


# --------------------------------------------------------------------------- tests


def test_glossary_has_banned_words():
    banned = load_banned()
    assert len(banned) >= 40, "docs/GLOSSARY.md lost its Banned column"
    phrases = {b.phrase.lower() for b in banned}
    # The retired words of WD-01 stay banned however the glossary is edited.
    for word in (
        "field availability",
        "playing times",
        "opening hours",
        "sent log",
        "blocked period",
        "soft block",
    ):
        assert word in phrases
    # The 2026-11-07 rulings: calendar items, messages and scheduling.
    for word in ("event", "events", "mail", "mails", "auto-place"):
        assert word in phrases, word


def test_calendar_item_category_has_no_allowance():
    """'Event category' was renamed 'Calendar item category'; no allowance may bring it back,
    and "e-mail" is never caught by the "mail" ban."""
    banned = [b for b in load_banned() if b.phrase.lower() in ("event", "mail")]
    for text in ("Event category", "Event categories", "Edit event"):
        assert hits_in(text, "templates/x.html", banned), text
    assert not hits_in("Send an e-mail", "templates/x.html", banned)
    assert hits_in("Send a mail", "templates/x.html", banned)


@pytest.mark.django_db
def test_open_templates_are_derived_from_the_views():
    """Team, join and public pages are in the set; capability-gated staff pages are not."""
    found = open_templates()
    for name in (
        "templates/join/form.html",
        "templates/team/schedule.html",
        "templates/league/detail.html",
    ):
        assert name in found, name
    for name in (
        "templates/setup/modules.html",
        "templates/people/setup.html",
        "templates/people/list.html",
    ):
        assert name not in found, name


def test_scanner_finds_what_it_should(tmp_path):
    """The scanner itself: a hit in a text node, an attribute, a literal, but not in a tag or comment."""
    banned = [Banned("Materials", None, "Documents")]
    page = tmp_path / "t.html"
    page.write_text(
        "{# Materials #}\n<a href=\"{% url 'materials:hub' %}\">Materials</a>\n"
        '<input placeholder="Open materials">\n<!-- materials -->\n<p class="materials">ok</p>\n',
        encoding="utf-8",
    )
    found = [(line, text) for line, text in template_texts(page) if hits_in(text, "t.html", banned)]
    assert [line for line, _ in found] == [2, 3]
    mod = tmp_path / "m.py"
    mod.write_text(
        '"""Materials."""\nX = "Open the Materials"\nY = "materials:hub"\n', encoding="utf-8"
    )
    assert [line for line, t in python_strings(mod) if hits_in(t, "m.py", banned)] == [2]
    js = "// Materials\nconst a = 'Materials hub'; const b = '/materials/';\n"
    assert [line for line, t in js_strings(js) if hits_in(t, "x.js", banned)] == [2]


def test_no_banned_word_in_sources():
    problems = scan_sources(load_banned())
    assert not problems, (
        f"{len(problems)} glossary-banned word(s) in user-facing text (docs/GLOSSARY.md):\n"
        + "\n".join(problems)
    )


PAGES = [
    "tournament:dashboard",
    "tournament:edit",
    "tournament:schedule_settings",
    "tournament:setup",
    "tournament:setup_modules",
    "tournament:setup_reminders",
    "tournament:setup_leagues",
    "tournament:setup_days",
    "tournament:setup_venue",
    "tournament:setup_plans",
    "tournament:setup_people",
    "tournament:setup_review",
    "tournament:ical_links",
    "tournament:roles",
    "tournament:role_permissions",
    "tournament:league_create",
    "tournament:league_detail",
    "tournament:league_select",
    "tournament:calendar",
    "tournament:team_event_list",
    "tournament:team_list_all",
    "tournament:join_links",
    "tournament:applications",
    "tournament:person_create",
    "tournament:activity",
    "tournament:mail_outgoing",
    "tournament:mail_drafts",
    "tournament:mail_compose",
    "tournament:locations",
    "tournament:people",
    "tournament:referee_list",
    "tournament:event_categories",
    "tournament:notification_settings",
    "tournament:mail_template_list",
]


LEAGUE_PAGES = {"tournament:league_detail"}


class _RenderedText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: list[tuple[int, str]] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        for name, value in attrs:
            if name in USER_ATTRS and value and not _identifier_like(value):
                self.texts.append((self.getpos()[0], value))

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.texts.append((self.getpos()[0], data))


@pytest.mark.django_db
def test_no_banned_word_in_rendered_pages(host_client, tournament, league):
    banned = load_banned()
    problems: dict[str, int] = {}
    rendered = 0
    for name in PAGES:
        kwargs = {"slug": tournament.slug}
        if name in LEAGUE_PAGES:
            kwargs["abbrev"] = league.abbrev
        url = reverse(name, kwargs=kwargs)
        response = host_client.get(url, follow=True)
        assert response.status_code == 200, f"{name} answered {response.status_code}"
        rendered += 1
        collector = _RenderedText()
        collector.feed(response.content.decode())
        for line, text in collector.texts:
            for found in hits_in(text, f"page:{name}", banned):
                problems.setdefault(f"{name}: {found}: {' '.join(text.split())[:90]!r}", line)
    assert rendered >= 25
    assert not problems, f"{len(problems)} banned word(s) in rendered pages:\n" + "\n".join(
        f"{key} (html line {line})" for key, line in sorted(problems.items())
    )


# ------------------------------------------------ FE-12c: a submit button reads "Save"

# Button texts that start with "Save" and name something else on purpose. Growing this needs the
# user's OK, like ALLOWED. Text -> reason.
SAVE_ALLOWED: dict[str, str] = {
    "Save with the localhost link Save with the localhost links": (
        "a second submit next to Save, in the warning about links that only open on one computer"
    ),
    "Save the suggested reminders": (
        "the one-time acceptance of the suggested defaults, next to per-place saves"
    ),
    "Save these for this place": "replaces one place's reminders; its siblings add or remove",
}

_SAVE_WORD = re.compile(r"^Save\s+(?!as\b|and\b)\w", re.IGNORECASE)
_SUBMIT_BUTTON = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.S | re.I)
_PRIMARY_LABEL = re.compile(r"""(?:primary_label|submit_label)\s*=\s*["']([^"']+)["']""")
_PY_SUBMIT_LABEL = re.compile(r"""submit_label\s*=\s*["']([^"']+)["']""")


def save_label_problems() -> list[str]:
    """Submit buttons, page-action primary labels and views' ``submit_label`` that read "Save
    <something>" instead of plain "Save" (FE-12c)."""
    problems = []

    def check(rel: str, line: int, label: str) -> None:
        label = re.sub(r"\{%\s*(?:if|elif|else|endif)\b.*?%\}", "|", label, flags=re.S)
        label = re.sub(r"\{%.*?%\}|\{\{.*?\}\}|<[^>]+>", " ", label)
        for part in (" ".join(p.split()) for p in label.split("|")):
            if _SAVE_WORD.match(part) and part not in SAVE_ALLOWED:
                problems.append(f'{rel}:{line}: button reads "{part}": FE-12c says "Save"')

    for path in sorted((ROOT / "templates").rglob("*.html")):
        if "rescue" in path.relative_to(ROOT / "templates").parts:
            continue
        rel, src = str(path.relative_to(ROOT)), path.read_text(encoding="utf-8")
        for m in _SUBMIT_BUTTON.finditer(src):
            if 'type="button"' in m.group(1):
                continue
            check(rel, src.count("\n", 0, m.start()) + 1, m.group(2))
        for m in _PRIMARY_LABEL.finditer(src):
            check(rel, src.count("\n", 0, m.start()) + 1, m.group(1))
    for app in ("core", "soccer"):
        for path in sorted((ROOT / app).rglob("*.py")):
            rel = path.relative_to(ROOT).parts
            if "tests" in rel or "migrations" in rel or path.name.startswith("test_"):
                continue
            src = path.read_text(encoding="utf-8")
            for m in _PY_SUBMIT_LABEL.finditer(src):
                check(str(path.relative_to(ROOT)), src.count("\n", 0, m.start()) + 1, m.group(1))
    return problems


def test_submit_buttons_read_save():
    problems = save_label_problems()
    assert not problems, "\n".join(problems)


def test_the_four_save_words_are_banned():
    banned = load_banned()
    for text in ("Save changes", "Save settings", "Save reminders", "Save leagues"):
        assert hits_in(text, "templates/x.html", banned), text
    assert not hits_in("Save", "templates/x.html", banned)
