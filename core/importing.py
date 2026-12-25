"""What the team, people and referee imports share: reading a CSV or JSON file, the rows a parser
returns, and writing the rows of a confirmed preview.

A file that cannot be read at all raises ``ValidationError`` with every reason; a problem in one
row stays on that row (``ParsedRow.errors``).
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import IO

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from core.activity.audit import import_context
from core.affiliation import (
    parse_regions,
    split_organizations,
    validate_organizations,
    validate_regions,
)
from core.archive import lock_tournament

# Lines of the file, so a team with several contact lines counts once per line.
MAX_ROWS = 2000
#: The key of a CSV row's cells beyond the header width, joined; absent when they are blank.
EXTRA_CELLS = "__extra__"

NUL_ERROR = "File contains NUL bytes. Save it as UTF-8 text (CSV UTF-8 in Excel) and re-upload."
JSON_NUL_ERROR = (
    "A value in the file contains a NUL character (\\u0000). Remove it and upload the file again."
)


@dataclass
class ParsedRow:
    """One row of the file, JSON-safe so the preview can wait in the session. ``row_number``
    counts the header as row 1; ``action`` is create / update / error, for a referee also
    unchanged, for a team also ``contact``: a line that adds a contact to the team row above it."""

    row_number: int
    action: str
    data: dict
    existing_pk: int | None = None
    errors: dict[str, str] = field(default_factory=dict)
    # Update rows only: human-readable "before → after" per changed field.
    diff: dict[str, str] = field(default_factory=dict)
    # Worth a look but no reason to block the import, keyed like ``errors``.
    warnings: dict[str, str] = field(default_factory=dict)
    # Contacts read from this line, for the preview; ``data["contacts"]`` holds the team's.
    contacts: list[dict] = field(default_factory=list)
    # Team rows with a contact list: stored contacts that would lose consent, each with the
    # host's options (see ``core.teams.contacts.import_decisions``).
    decisions: list[dict] = field(default_factory=list)
    # What an update writes over, in words (``describe_overwrites``).
    note: str = ""

    def __post_init__(self):
        if self.errors:
            self.action = "error"

    def refuse(self, column: str, message: str) -> None:
        """Make this an error row; a column keeps the first problem found in it."""
        self.action = "error"
        self.errors.setdefault(column, message)


@dataclass
class ParsedImport:
    rows: list[ParsedRow]
    summary: dict
    # The columns the file has, so absent ones can be left unchanged.
    columns: frozenset[str] = frozenset()
    # Notes on the whole file that block nothing, e.g. a column that is read but not used.
    file_warnings: list[str] = field(default_factory=list)


@dataclass
class Table:
    columns: list[str]
    #: ``(row number, cells by column)``; empty lines are left out but counted.
    rows: list[tuple[int, dict]]
    #: The unknown columns that were left out (``read_table(ignore_unknown=True)``).
    ignored: list[str]


# -- reading a file ----------------------------------------------------------------------


def decode_upload(upload: IO[bytes], *, nul_error: str = NUL_ERROR) -> str:
    """The upload as text.

    NUL is refused for the whole file: no cell needs it, and PostgreSQL rejects it in
    text, so a row carrying one would fail at confirm instead of in the preview.
    """
    try:
        # utf-8-sig strips the BOM Excel puts in front of the first header.
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("File is not valid UTF-8.") from None
    if "\x00" in text:
        raise ValidationError(nul_error)
    return text


def contains_nul(value) -> bool:
    """Whether any string in a decoded JSON value (keys included) holds a NUL."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                return True
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
    return False


def read_table(
    upload: IO[bytes],
    required: Iterable[str],
    optional: Iterable[str] = (),
    *,
    aliases: dict[str, str] | None = None,
    ignore_unknown: bool = False,
    is_json: bool = False,
) -> Table:
    """The file's rows, its header checked and its size capped.

    ``aliases`` maps a header spelling to the column it is read as. A JSON file is an array of
    objects keyed like the CSV header. An unknown column is an error, or left out of the rows
    with ``ignore_unknown``.
    """
    load = _load_json if is_json else _load_csv
    text = decode_upload(upload, nul_error=JSON_NUL_ERROR if is_json else NUL_ERROR)
    columns, rows = load(text, aliases or {})
    known = {*required, *optional}
    repeated = [name for name, count in Counter(columns).items() if count > 1]
    unknown = sorted({name or "(blank)" for name in columns if name not in known})
    problems = {
        "Duplicate column(s)": repeated,
        "Missing columns": set(required) - set(columns),
        "Unexpected columns": [] if ignore_unknown else unknown,
    }
    if any(problems.values()):
        raise ValidationError(
            [f"{what}: {', '.join(sorted(names))}" for what, names in problems.items() if names]
        )
    if len(rows) > MAX_ROWS:
        raise ValidationError(f"Too many rows ({len(rows)}). Max {MAX_ROWS} per import.")
    if unknown:
        known.add(EXTRA_CELLS)
        rows = [(n, {k: v for k, v in raw.items() if k in known}) for n, raw in rows]
    return Table(columns, rows, unknown)


def _load_csv(text: str, aliases: dict[str, str]):
    try:
        lines = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ValidationError(f"File is not valid CSV: {exc}") from None
    header = [name.strip() for name in lines[0]] if lines else []
    # Excel exports Europe's CSV with ``;``; the whole header then lands in one cell.
    if len(header) == 1 and ";" in header[0]:
        raise ValidationError("File looks semicolon-separated; save it as comma-separated CSV.")
    columns = [aliases.get(name, name) for name in header]
    rows = []
    for row_number, cells in enumerate(lines[1:], start=2):
        if not cells:
            continue
        raw = dict(zip(columns, cells, strict=False))
        if extra := "".join(cells[len(columns) :]).strip():
            raw[EXTRA_CELLS] = extra
        rows.append((row_number, raw))
    return columns, rows


def _load_json(text: str, aliases: dict[str, str]):
    try:
        items = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"File is not valid JSON: {exc}") from None
    except RecursionError:
        raise ValidationError("File is not valid JSON: it is nested too deeply.") from None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValidationError("JSON file must be an array of objects.")
    # A cell is a scalar or a flat list, as in the CSV: whoever reads one may recurse into it.
    if any(
        isinstance(value, dict)
        or (isinstance(value, list) and any(isinstance(v, list | dict) for v in value))
        for item in items
        for value in item.values()
    ):
        raise ValidationError(
            "JSON values must be text, numbers, true/false, null or a list of those."
        )
    # A "\u0000" escape decodes to the NUL the raw-text check already refuses.
    if contains_nul(items):
        raise ValidationError(JSON_NUL_ERROR)
    names = dict.fromkeys(name for item in items for name in item)
    rows = [{aliases.get(name, name): value for name, value in item.items()} for item in items]
    return [aliases.get(name, name) for name in names], list(enumerate(rows, start=2))


def csv_text(columns, rows: Iterable[dict], newline: str = "\r\n") -> str:
    """A CSV with a header and ``rows``; a cell a row leaves out is blank."""
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, restval="", lineterminator=newline)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


# -- checking rows -----------------------------------------------------------------------


def row_errors(raw: dict) -> dict[str, str]:
    """The errors a row starts with, before any of its cells is read."""
    if EXTRA_CELLS in raw:
        return {"__all__": "Row has extra cells beyond the header columns."}
    return {}


def check_length(value: str, column: str, limit: int, errors: dict) -> None:
    if len(value) > limit:
        errors[column] = f"Too long (max {limit} characters)."


def check_email(value: str, column: str, errors: dict) -> None:
    if not value:
        return
    try:
        validate_email(value)
    except ValidationError:
        errors[column] = f"Not a valid email: {value!r}"


def read_affiliations(cells: dict[str, str], data: dict, errors: dict) -> None:
    """The ``organizations`` and ``regions`` cells in ``cells``, as lists in ``data``."""
    if "organizations" in cells:
        organizations = split_organizations(cells["organizations"])
        try:
            validate_organizations(organizations)
        except ValidationError as exc:
            errors["organizations"] = exc.messages[0]
        else:
            data["organizations"] = organizations
    if "regions" in cells:
        try:
            regions = parse_regions(cells["regions"])
            validate_regions(regions)
        except ValueError as exc:
            errors["regions"] = (
                f"Not an RCJ region: {exc.args[0]!r}. Use region names or codes separated by "
                '";", e.g. Germany; new-zealand.'
            )
        except ValidationError as exc:
            errors["regions"] = exc.messages[0]
        else:
            data["regions"] = regions


def flag_same(rows: list[ParsedRow], keys_of, column: str, message) -> None:
    """Refuse the rows that stand for the same thing: they would overwrite each other on confirm.

    ``keys_of(row)`` lists the identities of a row. Rows that share one, directly or through a
    third row, are one group; each gets ``message(row, "3, 7")`` with the others' numbers.
    Rows with an error already are left out.
    """
    rows = [row for row in rows if row.action != "error"]
    parent = list(range(len(rows)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_with: dict = {}
    for index, row in enumerate(rows):
        for key in keys_of(row):
            parent[find(index)] = find(first_with.setdefault(key, index))
    groups: dict[int, list[ParsedRow]] = {}
    for index, row in enumerate(rows):
        groups.setdefault(find(index), []).append(row)
    for group in groups.values():
        if len(group) > 1:
            for row in group:
                others = ", ".join(str(r.row_number) for r in group if r is not row)
                row.refuse(column, message(row, others))


def summarize(rows: list[ParsedRow], actions=("create", "update", "error")) -> dict:
    counts = Counter(row.action for row in rows)
    return {action: counts[action] for action in actions}


# -- what an import writes over ----------------------------------------------------------


def _shown(value) -> str:
    if isinstance(value, list | tuple):
        value = "; ".join(map(str, value))
    return str(value) if value not in (None, "") else "empty"


def changed_cells(stored, data: dict, labels: dict[str, str]) -> list[str]:
    """``"seed 3 to 2"`` for every filled cell that differs from ``stored`` (a blank cell leaves
    the field alone)."""
    changes = []
    for name, label in labels.items():
        new = data.get(name)
        if new in (None, "", [], ()):
            continue
        before, after = _shown(getattr(stored, name)), _shown(new)
        if before != after:
            changes.append(f"{label} {before} to {after}")
    return changes


def describe_overwrites(rows: list[ParsedRow], stored, noun: str, describe) -> str:
    """What the update rows write over, for the confirm panel: ``"1 existing team: Alpha (seed 3
    to 2)"``. ``stored`` is the queryset the rows update; ``describe(row, object)`` gives the
    object's name and what changes, which also becomes ``row.note``."""
    updates = [row for row in rows if row.action == "update"]
    objects = stored.in_bulk([row.existing_pk for row in updates])
    notes = []
    for row in updates:
        if row.existing_pk in objects:
            name, row.note = describe(row, objects[row.existing_pk])
            notes.append(f"{name} ({row.note})")
    if not notes:
        return f"nothing: every row is a new {noun}"
    named = 8
    more = f", and {len(notes) - named} more" if len(notes) > named else ""
    plural = "s" if len(notes) != 1 else ""
    return f"{len(notes)} existing {noun}{plural}: {', '.join(notes[:named])}{more}"


# -- writing the confirmed rows ----------------------------------------------------------


class ImportRefused(Exception):
    """The confirmed import was rolled back; the message says why, for the host."""


class Unconfirmed(Exception):
    """The host has to tick a box of the preview first. ``counts`` replaces the summary's counts
    where the confirm found others than the preview."""

    def __init__(self, message: str, **counts):
        super().__init__(message)
        self.counts = counts


class ImportWriter:
    """Writes the rows of one confirmed preview, all or none (``write``).

    A subclass writes them in ``apply``, looping with ``for self.row in rows`` so that a
    failure names its row. ``request`` is the confirm post: who imports, and what they ticked.
    """

    #: The import's kind on its audit entries.
    audit_kind: str
    #: The model an update row changes, and what to call it.
    model: type
    noun: str
    #: Why a constraint can refuse a row the preview accepted.
    clash: str
    file_word = "CSV"

    def __init__(self, request, tournament):
        self.request = request
        self.tournament = tournament
        self.row: ParsedRow | None = None

    def ticked(self, name: str) -> bool:
        return self.request.POST.get(name) == "on"

    def write(self, rows: list[ParsedRow]) -> None:
        """Raises ``ImportRefused``, or ``Unconfirmed`` when a tick is missing; nothing is written
        then. The tournament row is locked first, which refuses an archived one (#213)."""
        try:
            with import_context(self.audit_kind), transaction.atomic():
                self.tournament = lock_tournament(self.tournament.pk)
                self.apply(rows)
        except self.model.DoesNotExist:
            raise ImportRefused(
                f"Import failed{self._where()}: {self.noun} was deleted after preview."
            ) from None
        except (IntegrityError, ValidationError) as exc:
            raise ImportRefused(
                f"Import failed{self._where()}: {self._reason(exc)}. "
                f"No rows were committed. Please re-upload your {self.file_word}."
            ) from exc

    def apply(self, rows: list[ParsedRow]) -> None:
        raise NotImplementedError

    def label(self, row: ParsedRow) -> str:
        """The row in a failure message, next to its number."""
        raise NotImplementedError

    def outcome(self, summary: dict) -> str:
        """What was imported, for the "Import complete" message."""
        return f"{summary['create']} created, {summary['update']} updated"

    def _where(self) -> str:
        return f" at row {self.row.row_number} ({self.label(self.row)})" if self.row else ""

    def _reason(self, exc) -> str:
        """Raw constraint text never reaches the host."""
        if isinstance(exc, IntegrityError) or any(
            word in message
            for message in exc.messages
            for word in ("Constraint", "unique", "UNIQUE constraint")
        ):
            return self.clash
        return "; ".join(exc.messages[:3]) or "invalid row data"
