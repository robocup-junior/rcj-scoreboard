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


def _validate_and_classify(data_rows, league):
    """Placeholder expanded in Tasks 4-5. Returns an empty list today.

    Split out as a named helper so the public ``parse_teams_csv`` does
    not churn across the three tasks; only this function grows.
    """
    del data_rows, league
    return []
