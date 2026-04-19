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


# ---------------------------------------------------------------------------
# Per-row validation
# ---------------------------------------------------------------------------


def test_row_with_blank_name_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv([",SK,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "name" in result.rows[0].errors


def test_row_with_blank_country_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


def test_row_with_invalid_country_code_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,GRM,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


def test_row_country_lowercase_is_normalized_to_upper():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,sk,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["country"] == "SK"


def test_row_with_non_integer_start_number_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,abc,,,"]), league)
    assert result.rows[0].action == "error"
    assert "start_number" in result.rows[0].errors


def test_row_with_non_integer_seed_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,xyz,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "seed" in result.rows[0].errors


def test_row_with_negative_integer_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,-1,,,"]), league)
    assert result.rows[0].action == "error"
    assert "start_number" in result.rows[0].errors


def test_row_with_blank_optional_integers_is_ok():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["seed"] is None
    assert result.rows[0].data["start_number"] is None


def test_row_with_invalid_mentor_email_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,not-an-email,"]), league)
    assert result.rows[0].action == "error"
    assert "mentor_email" in result.rows[0].errors


def test_row_with_blank_mentor_email_is_ok():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["mentor_email"] == ""


def test_row_strips_whitespace_on_every_cell():
    league = LeagueFactory()
    result = parse_teams_csv(
        _csv(["  Alice  ,  SK  , , , Bob Mentor , bob@example.test , Jr ; Ette "]),
        league,
    )
    assert result.rows[0].action == "create"
    data = result.rows[0].data
    assert data["name"] == "Alice"
    assert data["country"] == "SK"
    assert data["mentor_name"] == "Bob Mentor"
    assert data["mentor_email"] == "bob@example.test"
    assert data["members"] == "Jr ; Ette"


def test_row_members_over_4000_chars_is_error():
    league = LeagueFactory()
    big = "x" * 4001
    result = parse_teams_csv(_csv([f"Alice,SK,,,,,{big}"]), league)
    assert result.rows[0].action == "error"
    assert "members" in result.rows[0].errors


def test_row_name_over_120_chars_is_error():
    league = LeagueFactory()
    big = "x" * 121
    result = parse_teams_csv(_csv([f"{big},SK,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "name" in result.rows[0].errors


def test_row_mentor_name_over_200_chars_is_error():
    league = LeagueFactory()
    big = "x" * 201
    result = parse_teams_csv(_csv([f"Alice,SK,,,{big},,"]), league)
    assert result.rows[0].action == "error"
    assert "mentor_name" in result.rows[0].errors


# ---------------------------------------------------------------------------
# Upsert classification (create vs update)
# ---------------------------------------------------------------------------


def test_row_matching_existing_team_name_is_update():
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    existing = TeamFactory(league=league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,SK,,,,,"]), league)
    assert result.rows[0].action == "update"
    assert result.rows[0].existing_pk == existing.pk


def test_row_with_new_name_is_create():
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    TeamFactory(league=league, name="Existing")
    result = parse_teams_csv(_csv(["Newcomer,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].existing_pk is None


def test_row_matching_team_in_other_league_is_create_not_update():
    """Team names are unique per-league; a same-named team in a
    different league must not trigger an update classification."""
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    other_league = LeagueFactory()
    TeamFactory(league=other_league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].existing_pk is None


def test_summary_counts_creates_and_updates_separately():
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    TeamFactory(league=league, name="Existing1")
    TeamFactory(league=league, name="Existing2")
    rows = [
        "Existing1,SK,,,,,",  # update
        "Existing2,SK,,,,,",  # update
        "NewA,SK,,,,,",  # create
        "NewB,US,,,,,",  # create
        "NewC,JP,,,,,",  # create
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.summary == {"create": 3, "update": 2, "error": 0}


# ---------------------------------------------------------------------------
# Within-file duplicate detection
# ---------------------------------------------------------------------------


def test_duplicate_name_within_file_flags_both_rows_as_error():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",
        "Alice,US,,,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "error"
    assert result.rows[1].action == "error"
    assert "name" in result.rows[0].errors
    assert "name" in result.rows[1].errors
    # Messages should name the duplicating row numbers so the host can
    # locate them in the CSV.
    assert "3" in result.rows[0].errors["name"]  # row 3 duplicates row 2
    assert "2" in result.rows[1].errors["name"]


def test_duplicate_nonnull_start_number_within_file_flags_both_rows():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,7,,,",
        "Bob,US,,7,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "error"
    assert result.rows[1].action == "error"
    assert "start_number" in result.rows[0].errors
    assert "start_number" in result.rows[1].errors


def test_null_start_numbers_do_not_trigger_dup():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",  # null start_number
        "Bob,US,,,,,",  # null start_number
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "create"
    assert result.rows[1].action == "create"


def test_row_with_field_level_error_stays_error_even_if_classification_would_update():
    """A row that matches an existing team's name but also has an
    invalid country code must stay classified as error — field-level
    validation wins over upsert classification."""
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,GRM,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


# ---------------------------------------------------------------------------
# UTF-8 BOM handling (Excel-exported CSVs)
# ---------------------------------------------------------------------------


def test_parse_strips_utf8_bom_on_header():
    """Excel writes UTF-8 CSVs with a BOM (\ufeff) at the start of the
    file. The first header name must be recognized as 'name', not
    '\ufeffname'."""
    league = LeagueFactory()
    # Note the explicit BOM prefix on the bytes.
    body = b"\xef\xbb\xbf" + (HEADER + "\nAlice,SK,,,,,\n").encode("utf-8")
    result = parse_teams_csv(io.BytesIO(body), league)
    assert result.file_errors == []
    assert len(result.rows) == 1
    assert result.rows[0].action == "create"
    assert result.rows[0].data["name"] == "Alice"


# ---------------------------------------------------------------------------
# Upsert sparse semantics: blank cells on UPDATE rows are allowed
# ---------------------------------------------------------------------------


def test_update_row_with_blank_country_is_not_error():
    """Per spec §9.2, blank cells on UPDATE rows mean 'leave existing
    DB value alone' and must not be flagged as required-field errors."""
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    existing = TeamFactory(league=league, name="Robonauts", country="SK")
    # Only name present; country and everything else blank.
    result = parse_teams_csv(_csv(["Robonauts,,,,,,"]), league)
    assert result.rows[0].action == "update"
    assert result.rows[0].existing_pk == existing.pk
    assert result.rows[0].errors == {}
    # Blank country should not be carried into data as "" — it means
    # "leave alone" in the commit phase; the commit code skips blanks.
    assert result.rows[0].data.get("country", "") == ""


def test_update_row_with_blank_mentor_email_only_updates_single_field():
    """A host supplying name + mentor_email only (all other cells blank)
    on an UPDATE row must parse cleanly."""
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts", country="SK")
    result = parse_teams_csv(_csv(["Robonauts,,,,,new@example.test,"]), league)
    assert result.rows[0].action == "update"
    assert result.rows[0].errors == {}
    assert result.rows[0].data["mentor_email"] == "new@example.test"


def test_update_row_invalid_nonblank_country_is_still_error():
    """Blank = leave alone, but a non-blank bad code is still rejected
    on update rows."""
    from core.tests.factories import TeamFactory

    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts", country="SK")
    result = parse_teams_csv(_csv(["Robonauts,GRM,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


def test_create_row_with_blank_country_is_still_error():
    """Required-field rules still apply on CREATE rows."""
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Newcomer,,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


# ---------------------------------------------------------------------------
# Row-shape guards: extra cells and duplicate headers
# ---------------------------------------------------------------------------


def test_row_with_extra_cells_beyond_header_is_error():
    """A data row with more cells than the header must not silently
    drop the overflow — ``csv.DictReader`` stuffs extras under a
    restkey, and we flag the row so the host sees the problem."""
    league = LeagueFactory()
    # 8 cells, header has 7 columns -> one extra cell.
    result = parse_teams_csv(_csv(["Alice,SK,,,,,,OVERFLOW"]), league)
    assert result.rows[0].action == "error"
    # Error message must mention extra cells so the host can locate it.
    combined = " ".join(result.rows[0].errors.values()).lower()
    assert "extra" in combined


def test_duplicate_header_column_is_whole_file_error():
    """Two ``name`` columns would make DictReader keep only the last
    one, silently overwriting the first. Reject the file outright."""
    league = LeagueFactory()
    body = (
        "name,name,country,seed,start_number,mentor_name,mentor_email,members\nAlice,Bob,SK,,,,,\n"
    )
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert result.file_errors
    joined = " ".join(result.file_errors).lower()
    assert "duplicate" in joined
    assert "name" in joined
