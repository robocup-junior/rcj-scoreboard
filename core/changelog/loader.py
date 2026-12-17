"""Read ``CHANGELOG.md`` into dated releases for the What's new page."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path

from django.conf import settings
from markdown_it import MarkdownIt

logger = logging.getLogger(__name__)

CHANGELOG_PATH = Path(settings.BASE_DIR) / "CHANGELOG.md"

_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False})
_DATE_LINE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*$")
_CATEGORY_LINE = re.compile(r"^###\s+(.+?)\s*$")
_ENTRY_LINE = re.compile(r"^-\s+(.+?)\s*$")
_KINDS = frozenset({"added", "changed", "improved", "fixed", "removed"})


@dataclass(frozen=True)
class Entry:
    html: str


@dataclass(frozen=True)
class Section:
    title: str
    kind: str
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Release:
    date: date
    sections: tuple[Section, ...]


def parse_changelog(text: str) -> tuple[Release, ...]:
    """Parse the changelog; raise ``ValueError`` naming the line on a malformed file.

    The format is deliberately small: a ``## YYYY-MM-DD`` release, ``### Category``
    sections, and ``- entry`` bullets (continuation lines join the bullet). Entry text
    is rendered as inline Markdown with raw HTML disabled.
    """
    releases: dict[date, list[dict]] = {}
    current: list[dict] | None = None
    section: dict | None = None
    entry_lines: list[str] | None = None

    def close_entry() -> None:
        nonlocal entry_lines
        if entry_lines is None:
            return
        assert section is not None
        section["entries"].append(Entry(html=_MARKDOWN.renderInline(" ".join(entry_lines))))
        entry_lines = None

    def close_section(line_no: int, *, end_release: bool = False) -> None:
        close_entry()
        if section is not None and not section["entries"]:
            raise ValueError(f"line {line_no}: category has no entries")
        if end_release and current is not None and not current:
            raise ValueError(f"line {line_no}: release has no categories")

    lines = text.splitlines()
    for line_no, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            close_entry()
            continue
        if line.startswith("# "):
            close_entry()
            if releases:
                raise ValueError(f"line {line_no}: document title after a release")
            continue
        if match := _DATE_LINE.match(line):
            close_section(line_no, end_release=True)
            try:
                day = date.fromisoformat(match.group(1))
            except ValueError as exc:
                raise ValueError(f"line {line_no}: invalid date {match.group(1)!r}") from exc
            if day in releases:
                raise ValueError(f"line {line_no}: duplicate release date {day}")
            releases[day] = []
            current = releases[day]
            section = None
            continue
        if line.startswith("## "):
            raise ValueError(f"line {line_no}: expected '## YYYY-MM-DD', got {line!r}")
        if match := _CATEGORY_LINE.match(line):
            close_section(line_no)
            if current is None:
                raise ValueError(f"line {line_no}: section before the first release")
            title = match.group(1)
            kind = title.lower()
            if kind not in _KINDS:
                raise ValueError(f"line {line_no}: unknown category {title!r}")
            section = {"title": title, "kind": kind, "entries": []}
            current.append(section)
            continue
        if line.startswith("#") and not line.strip("#"):
            raise ValueError(f"line {line_no}: empty heading")
        if line.startswith("#### "):
            raise ValueError(f"line {line_no}: headings deeper than ### are not supported")
        if match := _ENTRY_LINE.match(line):
            close_entry()
            if section is None:
                raise ValueError(f"line {line_no}: entry outside a section")
            entry_lines = [match.group(1)]
            continue
        if line[0] in "-*+" and (len(line) == 1 or line[1].isspace()):
            raise ValueError(f"line {line_no}: expected '- ' followed by entry text")
        if entry_lines is not None:
            entry_lines.append(line)
            continue
        raise ValueError(f"line {line_no}: unexpected text {line!r}")
    close_section(len(lines) or 1, end_release=True)

    if not releases:
        return ()
    ordered = sorted(releases.items(), key=lambda item: item[0], reverse=True)
    return tuple(
        Release(
            date=day,
            sections=tuple(
                Section(title=s["title"], kind=s["kind"], entries=tuple(s["entries"]))
                for s in sections
            ),
        )
        for day, sections in ordered
    )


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
