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
    raw = file_like.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ParsedImport(
            rows=[],
            file_errors=["File is not valid UTF-8."],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Parse CSV ---
    buf = io.StringIO(text)
    try:
        reader = csv.DictReader(buf)
        header = set(reader.fieldnames or [])
        data_rows = list(reader)
    except csv.Error as exc:
        return ParsedImport(
            rows=[],
            file_errors=[f"File is not valid CSV: {exc}"],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Header validation ---
    missing = sorted(EXPECTED_COLUMNS - header)
    extra = sorted(header - EXPECTED_COLUMNS)
    file_errors: list[str] = []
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
_COUNTRIES = Countries()


def _validate_row(raw: dict, row_number: int) -> ParsedRow:
    """Validate one CSV row; return a ParsedRow with action=create or error.

    Classification (update vs create) is applied later by
    ``_validate_and_classify``; this helper only knows "is this row
    well-formed as a create candidate?" The distinction keeps the
    row-validation logic free of DB queries and therefore cheap to
    unit-test.
    """
    errors: dict[str, str] = {}
    data: dict = {}

    def _strip(key: str) -> str:
        return (raw.get(key) or "").strip()

    # name — required, max 120
    name = _strip("name")
    if not name:
        errors["name"] = "Required."
    elif len(name) > 120:
        errors["name"] = "Too long (max 120 characters)."
    data["name"] = name

    # country — required, valid ISO-2 (case-insensitive, normalized upper)
    country_raw = _strip("country")
    if not country_raw:
        errors["country"] = "Required."
    else:
        code = country_raw.upper()
        # django-countries `Countries()` exposes .countries dict keyed by
        # ISO-2 upper codes — membership check suffices.
        if code not in dict(_COUNTRIES):
            errors["country"] = f"Not a valid ISO-2 country code: {country_raw!r}"
        else:
            data["country"] = code

    # seed — optional positive int
    seed_raw = _strip("seed")
    if seed_raw == "":
        data["seed"] = None
    else:
        try:
            seed = int(seed_raw)
            if seed < 0:
                raise ValueError
            data["seed"] = seed
        except ValueError:
            errors["seed"] = f"Not a non-negative integer: {seed_raw!r}"

    # start_number — optional positive int
    sn_raw = _strip("start_number")
    if sn_raw == "":
        data["start_number"] = None
    else:
        try:
            sn = int(sn_raw)
            if sn < 0:
                raise ValueError
            data["start_number"] = sn
        except ValueError:
            errors["start_number"] = f"Not a non-negative integer: {sn_raw!r}"

    # mentor_name — optional, max 200
    mentor_name = _strip("mentor_name")
    if len(mentor_name) > 200:
        errors["mentor_name"] = "Too long (max 200 characters)."
    data["mentor_name"] = mentor_name

    # mentor_email — optional; validated when non-blank
    mentor_email = _strip("mentor_email")
    if mentor_email:
        try:
            _email_validator(mentor_email)
        except ValidationError:
            errors["mentor_email"] = f"Not a valid email: {mentor_email!r}"
    data["mentor_email"] = mentor_email

    # members — optional, max 4000 (TextField sanity cap)
    members = _strip("members")
    if len(members) > 4000:
        errors["members"] = "Too long (max 4000 characters)."
    data["members"] = members

    return ParsedRow(
        row_number=row_number,
        action="error" if errors else "create",
        data=data,
        errors=errors,
    )


def _validate_and_classify(data_rows, league):
    """Validate every row, classify create vs update, flag within-file dups."""
    rows: list[ParsedRow] = []
    for idx, raw in enumerate(data_rows, start=2):
        rows.append(_validate_row(raw, row_number=idx))

    # --- Upsert classification: flip "create" → "update" for rows
    #     whose name matches an existing team in this league.
    #     Gather candidate names, issue one SELECT.
    create_candidates = [r for r in rows if r.action == "create"]
    names = [r.data["name"] for r in create_candidates]
    if names:
        existing = {t.name: t.pk for t in league.teams.filter(name__in=names).only("pk", "name")}
        for row in create_candidates:
            pk = existing.get(row.data["name"])
            if pk is not None:
                row.action = "update"
                row.existing_pk = pk

    # --- Within-file duplicate detection (run AFTER classification so
    #     the final "action" reflects both row-level errors and dups).
    #     Duplicate NAME across rows → both flagged as error, regardless
    #     of whether they were previously create/update.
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
