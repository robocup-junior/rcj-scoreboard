"""Tests for core.csv_import.parse_teams_csv (issue #12).

Pure-parser tests: construct inputs via io.StringIO or io.BytesIO,
call parse_teams_csv directly, and assert on the ParsedImport
structure. No HTTP client, no session, no views.
"""

import io

import pytest

from core.csv_import import ParsedImport, parse_teams_csv
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _csv(rows: list[str]) -> io.BytesIO:
    """Build a BytesIO CSV with the standard header plus the given data rows."""
    body = HEADER + "\n" + "\n".join(rows) + ("\n" if rows else "")
    return io.BytesIO(body.encode("utf-8"))


# ---------------------------------------------------------------------------
# Return type contract
# ---------------------------------------------------------------------------


def test_parse_returns_ParsedImport_with_expected_attributes():
    league = LeagueFactory()
    result = parse_teams_csv(_csv([]), league)
    assert isinstance(result, ParsedImport)
    assert result.rows == []
    assert result.file_errors == []
    assert result.summary == {"create": 0, "update": 0, "error": 0}


# ---------------------------------------------------------------------------
# Whole-file errors
# ---------------------------------------------------------------------------


def test_parse_rejects_non_utf8_file():
    league = LeagueFactory()
    # 0xFF 0xFE is not valid UTF-8 on its own
    result = parse_teams_csv(io.BytesIO(b"\xff\xfe not utf8 \xff\xfe"), league)
    assert result.rows == []
    assert any("UTF-8" in err for err in result.file_errors)


def test_parse_rejects_missing_column():
    league = LeagueFactory()
    body = "name,country,seed,start_number,mentor_name,mentor_email\n"
    # members column missing
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert any("members" in err for err in result.file_errors)


def test_parse_rejects_unknown_column():
    league = LeagueFactory()
    body = "name,country,seed,start_number,mentor_name,mentor_email,members,extra\n"
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert any("extra" in err for err in result.file_errors)


def test_parse_rejects_over_500_rows():
    league = LeagueFactory()
    rows = [f"Team {i},SK,,,,,," for i in range(501)]  # 501 data rows
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows == []
    assert any("500" in err for err in result.file_errors)


def test_parse_accepts_exactly_500_rows():
    league = LeagueFactory()
    rows = [f"Team {i:03d},SK,,,,,," for i in range(500)]
    result = parse_teams_csv(_csv(rows), league)
    assert len(result.rows) == 500
    assert result.file_errors == []


def test_parse_short_circuits_when_file_errors_present():
    """If headers are wrong, no data rows should be parsed or returned."""
    league = LeagueFactory()
    body = "name,country\nalice,SK\nbob,US\n"
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert result.summary == {"create": 0, "update": 0, "error": 0}


# ---------------------------------------------------------------------------
# Happy path smoke (full row-level tests live in Task 4/5)
# ---------------------------------------------------------------------------


def test_parse_happy_path_three_new_rows_smoke():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",
        "Bob,US,1,7,Mentor Bob,bob@example.test,Bob jr; Bobette",
        "Charlie,JP,,,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.file_errors == []
    assert len(result.rows) == 3
    assert all(r.action == "create" for r in result.rows)
    assert result.summary == {"create": 3, "update": 0, "error": 0}


def test_parse_row_numbers_are_1_based_with_header_as_row_1():
    league = LeagueFactory()
    rows = ["Alice,SK,,,,,", "Bob,US,,,,,"]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].row_number == 2
    assert result.rows[1].row_number == 3
