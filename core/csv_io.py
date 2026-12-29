"""Shared CSV/upload parsing, validation, and HTTP response helpers for bulk imports."""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from typing import IO

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.db import IntegrityError
from django.db.models.constraints import BaseConstraint
from django.http import HttpResponse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django_countries import Countries

from core.affiliation import (
    parse_regions,
    split_organizations,
    validate_organizations,
    validate_regions,
)

# Lines of the file, so a row with continuation lines counts once per line.
MAX_ROWS = 2000
MAX_UPLOAD_BYTES = 1024 * 1024

# ``csv.DictReader`` restkey: cells beyond the header width land here.
EXTRA_CELLS_KEY = "__extra__"

email_validator = EmailValidator()
COUNTRY_CODES: frozenset[str] = frozenset(dict(Countries()))  # volunteers still have a country

NUL_ERROR = gettext_lazy(
    "File contains NUL bytes. Save it as UTF-8 text (CSV UTF-8 in Excel) and re-upload."
)
JSON_NUL_ERROR = gettext_lazy(
    "A value in the file contains a NUL character (\\u0000). Remove it and upload the file again."
)


@dataclass
class ParsedRow:
    """``row_number`` counts the header as row 1; ``action`` is create / update / error,
    or ``contact`` for a line that adds a contact to the team row above it."""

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
    # Update rows with a contact list: stored contacts that would lose consent, each with the
    # host's options (see ``core.teams.contacts.import_decisions``).
    decisions: list[dict] = field(default_factory=list)


@dataclass
class ParsedImport:
    """``file_errors`` are whole-file problems; when present ``rows`` is empty."""

    rows: list[ParsedRow]
    file_errors: list[str]
    summary: dict
    # Referee import: the columns the file has, so absent ones can be left unchanged.
    columns: frozenset[str] = frozenset()
    # Whole-file notes that block nothing, e.g. a column that is read but no longer used.
    file_warnings: list[str] = field(default_factory=list)


def file_error(*messages: str) -> ParsedImport:
    return ParsedImport(
        rows=[], file_errors=list(messages), summary={"create": 0, "update": 0, "error": 0}
    )


def decode_upload(file_like: IO[bytes], *, nul_error: str = NUL_ERROR) -> str | ParsedImport:
    """The upload as text, or the ``ParsedImport`` holding why it cannot be read.

    NUL is refused for the whole file: no cell needs it, and PostgreSQL rejects it in
    text, so a row carrying one would fail at confirm instead of in the preview.
    """
    try:
        # utf-8-sig strips the BOM Excel puts in front of the first header.
        text = file_like.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return file_error(_("File is not valid UTF-8."))
    if "\x00" in text:
        return file_error(str(nul_error))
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


def read_csv(
    file_like: IO[bytes],
    expected_columns: frozenset[str],
    optional_columns: frozenset[str] = frozenset(),
    *,
    aliases: dict[str, str] | None = None,
    ignored: list[str] | None = None,
):
    """Decoded data rows, or the ``ParsedImport`` holding the whole-file errors.

    With ``ignored`` given, unknown columns are not an error: their names are appended to it.
    """
    text = decode_upload(file_like)
    if isinstance(text, ParsedImport):
        return text

    try:
        reader = csv.DictReader(io.StringIO(text), restkey=EXTRA_CELLS_KEY)
        alias_map = aliases or {}
        fieldnames = [alias_map.get(name, name) for name in reader.fieldnames or []]
        reader.fieldnames = fieldnames
        data_rows = list(reader)
    except csv.Error as exc:
        return file_error(_("File is not valid CSV: %(error)s") % {"error": exc})

    # DictReader keeps only the last of repeated columns, and a set would hide the repeat.
    file_errors = []
    dupes = sorted(name for name, count in Counter(fieldnames).items() if count > 1)
    if dupes:
        file_errors.append(_("Duplicate column(s): %(columns)s") % {"columns": ", ".join(dupes)})
    header = set(fieldnames)
    missing = sorted(expected_columns - header)
    extra = sorted(header - expected_columns - optional_columns)
    if ignored is not None:
        ignored.extend(extra)
        extra = []
    if missing:
        file_errors.append(_("Missing columns: %(columns)s") % {"columns": ", ".join(missing)})
    if extra:
        file_errors.append(_("Unexpected columns: %(columns)s") % {"columns": ", ".join(extra)})
    if file_errors:
        return file_error(*file_errors)

    if len(data_rows) > MAX_ROWS:
        return file_error(
            _("Too many rows (%(count)s). Max %(max)s per import.")
            % {"count": len(data_rows), "max": MAX_ROWS}
        )
    return data_rows


def summarize(rows: list[ParsedRow]) -> dict:
    counts = Counter(row.action for row in rows)
    return {action: counts[action] for action in ("create", "update", "error")}


def check_length(value: str, field_name: str, max_len: int, errors: dict) -> None:
    if len(value) > max_len:
        errors[field_name] = _("Too long (max %(max)s characters).") % {"max": max_len}


def validate_organizations_cell(text: str, errors: dict, data: dict) -> None:
    organizations = split_organizations(text)
    try:
        validate_organizations(organizations)
    except ValidationError as exc:
        errors["organizations"] = exc.messages[0]
    else:
        data["organizations"] = organizations


def validate_regions_cell(text: str, errors: dict, data: dict) -> None:
    try:
        regions = parse_regions(text)
        validate_regions(regions)
    except ValueError as exc:
        errors["regions"] = _(
            "Not an RCJ region: %(region)s. Use region names or codes separated by "
            '";", e.g. Germany; new-zealand.'
        ) % {"region": repr(exc.args[0])}
    except ValidationError as exc:
        errors["regions"] = exc.messages[0]
    else:
        data["regions"] = regions


def failure_reason(exc: Exception, duplicate_reason: str) -> str:
    """A stable user-facing reason; raw DB constraint text never reaches the flash."""
    if isinstance(exc, IntegrityError):
        return duplicate_reason
    if isinstance(exc, ValidationError):
        raw_messages = exc.messages
        # Django's own message about a constraint, in the reader's language.
        violated = str(BaseConstraint.default_violation_error_message).partition("%(name)s")[0]
        marks = ("Constraint", "unique", violated)  # not translated: what the database says
        if any(mark in message for message in raw_messages for mark in marks):
            return duplicate_reason
        return "; ".join(raw_messages[:3]) or _("invalid row data")
    return _("An unexpected error occurred while saving.")


def validate_upload_size(uploaded_file, max_bytes: int = MAX_UPLOAD_BYTES):
    """Reject uploads over ``max_bytes`` (1 MB by default)."""
    if uploaded_file is not None and uploaded_file.size > max_bytes:
        raise ValidationError(
            _("File too large (max 1 MB). Got %(size)s bytes."),
            params={"size": uploaded_file.size},
        )
    return uploaded_file


def csv_response(content: str, filename: str, *, include_bom: bool = False) -> HttpResponse:
    """Downloadable UTF-8 CSV response (optionally prefixed with a BOM for Excel)."""
    body = f"\ufeff{content}" if include_bom else content
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
