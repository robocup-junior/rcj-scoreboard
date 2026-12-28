"""Finds texts on translated pages that nobody marked, so nobody could translate them.

A guess by looks: text between tags, attributes people read or hear, and strings that read like a
sentence or a label. Mark names that stay as they are with ``translate="no"`` in a template,
``# not translated`` in Python and ``// not translated`` in a script.
"""

import ast
import re
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings

from core.i18n import catalogs, pages

_GONE = re.compile(
    r"\{%\s*comment\b.*?\{%\s*endcomment\s*%\}|\{#.*?#\}"
    r"|\{%\s*blocktrans(?:late)?\b.*?\{%\s*endblocktrans(?:late)?\s*%\}",
    re.DOTALL,
)
_TEMPLATE_TAG = re.compile(r"\{%\s*(\w+)(.*?)%\}|\{\{(.*?)\}\}", re.DOTALL)
_LINK = re.compile(r"\{%\s*(?:extends|include)\s.*?%\}", re.DOTALL)
_FILE = re.compile(r"[\"']([^\"'\s]+\.(?:html|txt))[\"']")  # also in controls="…"
_TAG_STRING = re.compile(r"(_\()?(?:\"([^\"]*)\"|'([^']*)')")
# Tags whose strings are names of things, not text.
_QUIET_TAGS = {"trans", "translate", "url", "static", "load", "if", "elif", "ifchanged", "extends"}
_READ_ATTRIBUTES = {"title", "placeholder", "alt", "aria-label", "aria-description", "label"}
_WORD = re.compile(r"[^\W\d_]{2,}")
_LABEL = re.compile(r"\W*(?:[A-Z][a-z]+|[A-Z]{2,} [a-z])")  # also "QR code for …"
_SENTENCE = re.compile(r"[a-z']+(?: [\w'\u2019,]+){2,}[.!?…]?")
_FRAGMENT = re.compile(r"\W* [a-z]+(?: [a-z]+)*\W*")
# Character references, and our names, which stay as they are.
_IGNORED = re.compile(r"&#?\w+;|RCJ Scoreboard|RoboCup Junior")
_MARKERS = set(catalogs._FUNCTIONS)


class _Texts(HTMLParser):
    VOID = frozenset({"br", "hr", "img", "input", "link", "meta", "source", "wbr", "col"})

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.found, self.quiet = [], []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        silent = tag in {"script", "style"} or attributes.get("translate") == "no"
        for name, value in attributes.items():
            if not value or silent or self.quiet:
                continue
            read = name in _READ_ATTRIBUTES or (
                name == "value"
                and tag == "input"
                and attributes.get("type") in {"submit", "button"}
            )
            if (
                _WORD.search(_IGNORED.sub(" ", value))
                if read
                else (name.startswith("data-") and _LABEL.match(value))
            ):
                self.found.append((self.getpos()[0], f'{name}="{value.strip()}"'))
        if tag not in self.VOID and (silent or self.quiet):
            self.quiet.append(tag)

    def handle_startendtag(self, tag, attrs):
        depth = len(self.quiet)
        self.handle_starttag(tag, attrs)
        del self.quiet[depth:]

    def handle_endtag(self, tag):
        if self.quiet and self.quiet[-1] == tag:
            self.quiet.pop()

    def handle_data(self, data):
        if not self.quiet and _WORD.search(_IGNORED.sub(" ", data)):
            self.found.append((self.getpos()[0], " ".join(data.split())))


def _blank(match):
    return " " + "\n" * match[0].count("\n")


def template_texts(source):
    """``(line, text)`` for each unmarked text of a template."""
    source = _GONE.sub(_blank, source)
    for tag in _TEMPLATE_TAG.finditer(source):
        if tag[1] in _QUIET_TAGS:
            continue
        inside = tag[2] if tag[3] is None else tag[3]
        for string in _TAG_STRING.finditer(inside):
            text = string[2] or string[3] or ""
            if not string[1] and _LABEL.match(text):
                yield source.count("\n", 0, tag.start()) + 1, text
    parser = _Texts()
    parser.feed(_TEMPLATE_TAG.sub(_blank, source))
    parser.close()
    yield from parser.found


def reached_templates(names=pages.TEMPLATES, later=pages.TEMPLATES_LATER):
    """The listed templates and all they extend or include, as ``{name: source}``."""
    found, waiting = {}, list(names)
    while waiting:
        name = waiting.pop()
        if name in found or name in later:
            continue
        path = settings.BASE_DIR / "templates" / name
        if name.startswith("django/") and not path.exists():
            continue  # Django's own template
        found[name] = path.read_text(encoding="utf-8")
        for link in _LINK.findall(found[name]):
            waiting.extend(_FILE.findall(link))
    return found


def _reads_like_text(text):
    return bool(_LABEL.match(text) or _SENTENCE.fullmatch(text.strip()))


def _named(tree, name):
    """The top-level ``name``, or ``Class.name`` inside a class."""
    node = tree
    for part in name.split("."):
        node = next(
            (
                child
                for child in node.body
                if getattr(child, "name", None) == part
                or any(getattr(target, "id", None) == part for target in _targets(child))
            ),
            None,
        )
        if node is None:
            raise LookupError(f"{name} does not exist")
    return node


def _targets(node):
    return getattr(node, "targets", None) or [getattr(node, "target", None)]


def python_texts(source, names=()):
    """``(line, text)`` for each unmarked text of a Python file, or of the named parts of it."""
    lines = source.splitlines()
    tree = ast.parse(source)
    if names:
        tree.body = [_named(tree, name) for name in names]
    waiting = [tree]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.Call):
            # ``collect`` finds only the bare names, so ``translation.gettext("…")`` is unmarked.
            called = getattr(node.func, "id", None)
            owner = getattr(getattr(node.func, "value", None), "id", "")
            if called in _MARKERS or owner in {"logger", "re"}:
                continue
        if isinstance(node, ast.Constant | ast.JoinedStr):
            parts = node.values if isinstance(node, ast.JoinedStr) else [node]
            text = "".join(
                str(getattr(part, "value", "")) if isinstance(part, ast.Constant) else "{}"
                for part in parts
            )
            marked = any(
                "# not translated" in line for line in lines[node.lineno - 1 : node.end_lineno]
            )
            is_text = isinstance(node, ast.JoinedStr) or isinstance(node.value, str)
            if is_text and not marked and _reads_like_text(text):
                yield node.lineno, text
            continue
        body = getattr(node, "body", None)
        children = list(ast.iter_child_nodes(node))
        if isinstance(node, ast.Subscript):
            children.remove(node.slice)  # the name of a key or a header
        first = body[0] if isinstance(body, list) and body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            children.remove(first)  # the docstring
        waiting.extend(children)


_JS_TOKEN = re.compile(
    r"/\*.*?\*/|//[^\n]*|(?P<call>\bn?p?gettext\((?:\s*\+?\s*(?:\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'),?)*)"
    r"|\"(?P<double>(?:\\.|[^\"\\\n])*)\"|'(?P<single>(?:\\.|[^'\\\n])*)'|`(?P<tick>[^`]*)`",
    re.DOTALL,
)
# Names of keys, headers and events that look like labels.
_JS_NAMES = re.compile(
    r"Accept|Delete|Backspace|Escape|Enter|Tab|Space|Home|End|Arrow\w+|Page(Up|Down)|DOMContentLoaded|Content-Type|Abort\w+"
    r"|IntersectionObserver|X-[\w-]+|\W*(translate|rotate|scale)\("
)


# What a script puts into a class attribute: pieces like ' sel' are no text.
_JS_CLASS = re.compile(
    r"\bclass(?:Name)?\b\s*[:=]\s*(?:'[^'\n]*'|\"[^\"\n]*\"|\([^()\n]*\)|=>|[^,;}>`'\"\n])+"
)


def script_texts(source):
    lines = source.splitlines()
    source = _JS_CLASS.sub(_blank, source)
    for token in _JS_TOKEN.finditer(source):
        text = token["double"] or token["single"] or token["tick"]
        if not text or _JS_NAMES.fullmatch(text):
            continue
        line = source.count("\n", 0, token.start()) + 1
        if "// not translated" in lines[line - 1]:
            continue
        if _reads_like_text(text) or _FRAGMENT.fullmatch(text):
            yield line, text


def unmarked():
    """One line per unmarked text on the translated pages."""
    found = []
    for name, source in sorted(reached_templates().items()):
        found += [f"templates/{name}:{line}: {text}" for line, text in template_texts(source)]
    for entry in pages.PYTHON:
        path, _, names = entry.partition("::")
        source = Path(settings.BASE_DIR, path).read_text(encoding="utf-8")
        texts = python_texts(source, names.split(",") if names else ())
        found += [f"{path}:{line}: {text}" for line, text in sorted(texts)]
    for path in pages.SCRIPTS:
        source = Path(settings.BASE_DIR, path).read_text(encoding="utf-8")
        found += [f"{path}:{line}: {text}" for line, text in script_texts(source)]
    return found
