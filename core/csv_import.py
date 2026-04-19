"""Pure CSV parser for bulk team import (issue #12).

``parse_teams_csv(file_like, league)`` returns a :class:`ParsedImport`
describing each row's action (``create`` / ``update`` / ``error``),
whole-file errors (bad headers, non-UTF-8, size caps), and a summary
tally. No DB writes, no session access, no request dependency —
testable via ``io.BytesIO`` without HTTP plumbing.

Tasks 3-5 build this module incrementally:

* Task 3 (this) — dataclasses, decode, header validation, row-count cap.
* Task 4 — per-row field validation.
* Task 5 — create-vs-update classification + within-file dup checks.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from typing import IO

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django_countries import Countries

from core.models import League

EXPECTED_COLUMNS = frozenset(
    {
        "name",
        "country",
        "seed",
        "start_number",
        "mentor_name",
        "mentor_email",
        "members",
    }
)

MAX_ROWS = 500

# Key that ``csv.DictReader`` uses to stash overflow cells on rows with
# more fields than the header. A non-empty value here means the row had
# extra cells beyond the header columns — we surface that as a row-level
# error rather than silently dropping the overflow.
_EXTRA_CELLS_KEY = "__extra__"


@dataclass
class ParsedRow:
    """One data row's parse outcome.

    ``row_number`` is 1-based with the header as row 1, so the first
    data row is row 2.

    ``action`` is one of ``"create"`` / ``"update"`` / ``"error"``.
    ``data`` holds normalized field values (country upper-cased,
    integers parsed, whitespace stripped); error rows keep whatever
    was successfully normalized so the preview can still render the
    row cells.

    ``existing_pk`` is set when ``action == "update"`` (the pk of the
    Team that this row will update). ``errors`` is a per-field error
    map when ``action == "error"``.
    """

    row_number: int
    action: str
    data: dict
    existing_pk: int | None = None
    errors: dict[str, str] = field(default_factory=dict)


@dataclass
class ParsedImport:
    """The full parse result.

    ``rows`` holds one ParsedRow per data row, in CSV order (errors
    included — the preview renders them).
    ``file_errors`` is a list of whole-file error messages (bad
    headers, size cap, encoding). When non-empty, ``rows`` is empty
    and the upload view re-renders the upload form.
    ``summary`` is a tally of action counts used by the preview
    banner.
    """

    rows: list[ParsedRow]
    file_errors: list[str]
    summary: dict


def parse_teams_csv(file_like: IO[bytes], league: League) -> ParsedImport:
    """Parse and classify a team-import CSV.

    Short-circuits on whole-file errors: if the file is non-UTF-8, if
    the header set is wrong, or if the data-row count exceeds
    ``MAX_ROWS``, ``rows`` is empty and ``file_errors`` carries the
    reason.

    Per-row validation and classification land in Tasks 4-5.
    """
    # --- Decode ---
    # Use ``utf-8-sig`` so an Excel-exported CSV that starts with the
    # UTF-8 BOM (``\ufeff``) does not leave a stray BOM on the first
    # header name and break header validation. Plain UTF-8 input (no
    # BOM) is still accepted unchanged — ``utf-8-sig`` only strips a
    # BOM when one is present.
    raw = file_like.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ParsedImport(
            rows=[],
            file_errors=["File is not valid UTF-8."],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Parse CSV ---
    # ``restkey`` captures any cells beyond the header width under the
    # sentinel key so ``_parse_row`` can flag rows with extra cells as
    # errors rather than silently dropping them.
    buf = io.StringIO(text)
    try:
        reader = csv.DictReader(buf, restkey=_EXTRA_CELLS_KEY)
        fieldnames = list(reader.fieldnames or [])
        data_rows = list(reader)
    except csv.Error as exc:
        return ParsedImport(
            rows=[],
            file_errors=[f"File is not valid CSV: {exc}"],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Header validation ---
    # Reject duplicate header columns first: ``DictReader`` would keep
    # only the LAST value for a repeated name, silently overwriting
    # earlier columns. A plain set-based missing/extra check would miss
    # this because the set collapses the duplicate.
    file_errors: list[str] = []
    counts = Counter(fieldnames)
    dupes = sorted(name for name, count in counts.items() if count > 1)
    if dupes:
        file_errors.append(f"Duplicate column(s): {', '.join(dupes)}")
    header = set(fieldnames)
    missing = sorted(EXPECTED_COLUMNS - header)
    extra = sorted(header - EXPECTED_COLUMNS)
    if missing:
        file_errors.append(f"Missing columns: {', '.join(missing)}")
    if extra:
        file_errors.append(f"Unexpected columns: {', '.join(extra)}")
    if file_errors:
        return ParsedImport(
            rows=[],
            file_errors=file_errors,
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Row count cap ---
    if len(data_rows) > MAX_ROWS:
        return ParsedImport(
            rows=[],
            file_errors=[f"Too many rows ({len(data_rows)}). Max {MAX_ROWS} per import."],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Per-row validation + classification (Tasks 4-5) ---
    # Task 3 stops here; no rows are parsed yet. Tasks 4 and 5 replace
    # this block with full row handling. Until then, any successful
    # header parse returns an empty rows list with an empty summary.
    rows: list[ParsedRow] = _validate_and_classify(data_rows, league)
    summary = {
        "create": sum(1 for r in rows if r.action == "create"),
        "update": sum(1 for r in rows if r.action == "update"),
        "error": sum(1 for r in rows if r.action == "error"),
    }
    return ParsedImport(rows=rows, file_errors=[], summary=summary)


_email_validator = EmailValidator()
# Pre-compute the ISO-2 country code set once at import time. Membership
# checks against ``django_countries.Countries`` would otherwise rebuild
# a dict per row (``dict(Countries())`` iterates the full catalogue),
# which is needless work when parsing hundreds of rows.
_COUNTRY_CODES: frozenset[str] = frozenset(dict(Countries()))


def _required_str(value: str, field_name: str, max_len: int, errors: dict, data: dict) -> None:
    """Required string: blank → ``Required.``, else max-length-check."""
    if not value:
        errors[field_name] = "Required."
    elif len(value) > max_len:
        errors[field_name] = f"Too long (max {max_len} characters)."
    data[field_name] = value


def _optional_str(value: str, field_name: str, max_len: int, errors: dict, data: dict) -> None:
    """Optional string: blank is fine, overlong is an error."""
    if len(value) > max_len:
        errors[field_name] = f"Too long (max {max_len} characters)."
    data[field_name] = value


def _optional_non_negative_int(value: str, field_name: str, errors: dict, data: dict) -> None:
    """Optional non-negative int: blank → ``None``, else int(>=0)."""
    if value == "":
        data[field_name] = None
        return
    try:
        parsed = int(value)
        if parsed < 0:
            raise ValueError
    except ValueError:
        errors[field_name] = f"Not a non-negative integer: {value!r}"
    else:
        data[field_name] = parsed


def _parse_row(raw: dict, row_number: int) -> ParsedRow:
    """Normalize and shape-check one CSV row into a ParsedRow.

    Only two kinds of check run here: ones that are needed to classify
    the row (``name`` must be non-blank so we can look it up), and
    shape-level validation that applies equally to create and update
    rows (duplicate fields, malformed ints, overlong strings, etc.).

    Action-sensitive required-field checks (e.g. "country is required
    on create rows but blank-means-leave-alone on update rows") live
    in ``_apply_required_checks`` and run after classification.
    """
    errors: dict[str, str] = {}
    data: dict = {}

    def _strip(key: str) -> str:
        return (raw.get(key) or "").strip()

    # Extra cells beyond the header width — ``csv.DictReader`` parks
    # them under ``restkey``. Any non-empty overflow is a row-level
    # error so the host sees the truncation rather than losing data.
    overflow = raw.get(_EXTRA_CELLS_KEY) or []
    if any((cell or "").strip() for cell in overflow):
        errors["__all__"] = "Row has extra cells beyond the header columns."

    # name — required on every row (needed for classification).
    _required_str(_strip("name"), "name", 120, errors, data)

    # country — validate shape when non-blank; required-ness is
    # action-dependent and checked in ``_apply_required_checks``.
    country_raw = _strip("country")
    if country_raw:
        code = country_raw.upper()
        if code not in _COUNTRY_CODES:
            errors["country"] = f"Not a valid ISO-2 country code: {country_raw!r}"
        else:
            data["country"] = code

    _optional_non_negative_int(_strip("seed"), "seed", errors, data)
    _optional_non_negative_int(_strip("start_number"), "start_number", errors, data)
    _optional_str(_strip("mentor_name"), "mentor_name", 200, errors, data)

    # mentor_email — optional; validated when non-blank.
    mentor_email = _strip("mentor_email")
    if mentor_email:
        try:
            _email_validator(mentor_email)
        except ValidationError:
            errors["mentor_email"] = f"Not a valid email: {mentor_email!r}"
    data["mentor_email"] = mentor_email

    # members — optional, capped at 4000 (TextField sanity cap).
    _optional_str(_strip("members"), "members", 4000, errors, data)

    return ParsedRow(
        row_number=row_number,
        # Tentative: may flip to "update" after classification, or to
        # "error" if required-field checks or dup checks add entries
        # to ``errors``.
        action="error" if errors else "create",
        data=data,
        errors=errors,
    )


# Fields that are required on CREATE rows but "leave alone" on UPDATE
# rows (per spec §9.2 sparse-upsert semantics). ``name`` is required
# unconditionally (see ``_parse_row``).
_CREATE_REQUIRED_FIELDS = ("country",)


def _apply_required_checks(row: ParsedRow) -> None:
    """Apply required-field checks whose semantics depend on action.

    On a CREATE row, ``country`` is required. On an UPDATE row, a
    blank country means "leave the existing DB value alone" and is
    therefore allowed. Called after classification so the action is
    already known.
    """
    if row.action != "create":
        return
    for field_name in _CREATE_REQUIRED_FIELDS:
        if row.data.get(field_name):
            continue
        row.errors.setdefault(field_name, "Required.")
    if row.errors:
        row.action = "error"


def _validate_and_classify(data_rows, league):
    """Parse, classify create vs update, apply required checks, and
    flag within-file dups. Order matters: classification must precede
    required-field checks so sparse-upsert semantics apply.
    """
    rows: list[ParsedRow] = [
        _parse_row(raw, row_number=idx) for idx, raw in enumerate(data_rows, start=2)
    ]

    # --- Upsert classification: flip "create" → "update" for rows
    #     whose name matches an existing team in this league. Error
    #     rows are skipped only when the error is on ``name`` itself
    #     (we cannot look up a blank name); rows with non-name shape
    #     errors still participate in classification so blank-country
    #     does not block an update.
    classifiable = [r for r in rows if r.data.get("name") and "name" not in r.errors]
    names = [r.data["name"] for r in classifiable]
    if names:
        existing = {t.name: t.pk for t in league.teams.filter(name__in=names).only("pk", "name")}
        for row in classifiable:
            pk = existing.get(row.data["name"])
            if pk is None:
                continue
            row.existing_pk = pk
            # Rows with no shape errors become "update"; rows that
            # already carry shape errors stay "error" but retain the
            # pk so downstream tooling could correlate them.
            if row.action == "create":
                row.action = "update"

    # --- Apply action-sensitive required-field checks. After this
    #     pass, any row missing a required field on create will have
    #     action="error".
    for row in rows:
        _apply_required_checks(row)

    # --- Within-file duplicate detection (run AFTER classification +
    #     required checks so the final "action" reflects row-level
    #     errors). Duplicate NAME across non-error rows → all flagged
    #     as error.
    name_rows: dict[str, list[ParsedRow]] = {}
    for row in rows:
        if row.action == "error":
            continue
        name_rows.setdefault(row.data["name"], []).append(row)
    for dup_rows in name_rows.values():
        if len(dup_rows) > 1:
            row_numbers = [r.row_number for r in dup_rows]
            for row in dup_rows:
                others = [str(n) for n in row_numbers if n != row.row_number]
                row.action = "error"
                row.errors["name"] = f"Duplicate of row(s) {', '.join(others)} in this file."

    # --- Duplicate non-null start_number across rows → same treatment.
    sn_rows: dict[int, list[ParsedRow]] = {}
    for row in rows:
        if row.action == "error":
            continue
        sn = row.data.get("start_number")
        if sn is None:
            continue
        sn_rows.setdefault(sn, []).append(row)
    for sn, dup_rows in sn_rows.items():
        if len(dup_rows) > 1:
            row_numbers = [r.row_number for r in dup_rows]
            for row in dup_rows:
                others = [str(n) for n in row_numbers if n != row.row_number]
                row.action = "error"
                row.errors["start_number"] = (
                    f"Duplicate start_number {sn} with row(s) {', '.join(others)} in this file."
                )

    return rows
