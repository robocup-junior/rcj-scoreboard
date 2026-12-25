"""Read ``CHANGELOG.md`` into dated releases for the What's new page."""

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path

from django.conf import settings
from markdown_it import MarkdownIt

logger = logging.getLogger(__name__)

CHANGELOG_PATH = Path(settings.BASE_DIR) / "CHANGELOG.md"

_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
#: The block tokens of a well-formed file besides the headings' and entries' own.
_BLOCKS = frozenset(
    {"inline", "heading_close", "paragraph_open", "paragraph_close"}
    | {"bullet_list_open", "bullet_list_close", "list_item_open", "list_item_close"}
)
_KINDS = frozenset({"added", "changed", "improved", "fixed", "removed"})


@dataclass(frozen=True)
class Entry:
    html: str


@dataclass(frozen=True)
class Section:
    title: str
    entries: list[Entry] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.title.lower()


@dataclass(frozen=True)
class Release:
    date: date
    sections: list[Section] = field(default_factory=list)


def parse_changelog(text: str) -> tuple[Release, ...]:
    """The releases of the changelog, newest first; raise ``ValueError`` saying where a file is
    malformed.

    The format is deliberately small: a ``## YYYY-MM-DD`` release, ``### Category``
    sections, and ``- entry`` bullets of one paragraph. Entry text is rendered as inline
    Markdown with raw HTML disabled.
    """
    releases: dict[date, Release] = {}
    release: Release | None = None
    section: Section | None = None
    tokens = _MARKDOWN.parse(text)
    for index, token in enumerate(tokens):
        kind, before = token.type, tokens[index - 1].type
        problem = ""
        if kind == "heading_open":
            title = tokens[index + 1].content
            if token.tag == "h2" and _DATE.fullmatch(title):
                release, section = Release(date.fromisoformat(title)), None
                if release.date in releases:
                    problem = f"duplicate release date {title}"
                releases[release.date] = release
            elif token.tag == "h3" and release and title.lower() in _KINDS:
                section = Section(title)
                release.sections.append(section)
            elif token.tag != "h1" or release:
                problem = f"unexpected heading {title!r}"
        elif kind == "inline" and before == "paragraph_open":
            if not section or token.level != 3 or tokens[index - 2].type != "list_item_open":
                problem = "text outside an entry"
            else:
                line = " ".join(token.content.split("\n"))
                section.entries.append(Entry(html=_MARKDOWN.renderInline(line)))
        elif kind == "list_item_close" and before == "list_item_open":
            token, problem = tokens[index - 1], "empty entry"
        elif kind not in _BLOCKS:
            problem = f"unexpected {kind}"
        if problem:
            raise ValueError(f"line {token.map[0] + 1}: {problem}")
    for day, found in releases.items():
        if not found.sections or not all(part.entries for part in found.sections):
            raise ValueError(f"{day}: a release or category without entries")
    return tuple(sorted(releases.values(), key=lambda r: r.date, reverse=True))


@cache
def _load_releases(path: Path) -> tuple[Release, ...]:
    try:
        return parse_changelog(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        logger.exception("Could not load CHANGELOG.md; hiding release notes")
        return ()


def get_releases() -> tuple[Release, ...]:
    return _load_releases(CHANGELOG_PATH)


def latest_release() -> Release | None:
    releases = get_releases()
    return releases[0] if releases else None
