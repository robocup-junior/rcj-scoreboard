import io

import pytest

from core.csv_import import parse_teams_csv
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db

HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"
EMPTY_SUMMARY = {"create": 0, "update": 0, "error": 0}


def _csv(*rows: str) -> io.BytesIO:
    return io.BytesIO((HEADER + "\n" + "".join(f"{row}\n" for row in rows)).encode())


@pytest.fixture
def league():
    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts", country="SK")
    TeamFactory(league=LeagueFactory(), name="Elsewhere")
    return league


def _parse(league, *rows):
    return parse_teams_csv(_csv(*rows), league)


def test_empty_file_parses_to_nothing(league):
    result = _parse(league)
    assert (result.rows, result.file_errors, result.summary) == ([], [], EMPTY_SUMMARY)


@pytest.mark.parametrize(
    "body, expected",
    [
        (b"\xff\xfe not utf8 \xff\xfe", "UTF-8"),
        (b"name,country,seed,start_number,mentor_name,mentor_email\n", "members"),
        ((HEADER + ",extra\n").encode(), "extra"),
        (b"name,country\nalice,SK\nbob,US\n", "Missing columns"),
        (b"name,name,country,seed,start_number,mentor_name,mentor_email,members\n", "Duplicate"),
        (_csv(*[f"Team {i},SK,,,,," for i in range(501)]).getvalue(), "500"),
    ],
)
def test_whole_file_errors_short_circuit(league, body, expected):
    result = parse_teams_csv(io.BytesIO(body), league)
    assert result.rows == []
    assert result.summary == EMPTY_SUMMARY
    assert expected in " ".join(result.file_errors)


def test_accepts_500_rows_and_a_utf8_bom(league):
    assert len(_parse(league, *[f"Team {i:03d},SK,,,,," for i in range(500)]).rows) == 500
    result = parse_teams_csv(io.BytesIO(b"\xef\xbb\xbf" + _csv("Alice,SK,,,,,").getvalue()), league)
    assert result.file_errors == []
    assert result.rows[0].data["name"] == "Alice"


def test_valid_rows_normalise_and_number_from_two(league):
    result = _parse(
        league,
        "  Alice  ,  sk  , , , Bob Mentor , bob@example.test , Jr ; Ette ",
        "Bob,US,1,7,Mentor Bob,bob@example.test,Bob jr",
    )
    alice, bob = result.rows
    assert [alice.row_number, bob.row_number] == [2, 3]
    assert alice.action == bob.action == "create"
    assert alice.data == {
        "name": "Alice",
        "country": "SK",
        "seed": None,
        "start_number": None,
        "mentor_name": "Bob Mentor",
        "mentor_email": "bob@example.test",
        "members": "Jr ; Ette",
    }
    assert (bob.data["seed"], bob.data["start_number"]) == (1, 7)
    assert result.summary == {"create": 2, "update": 0, "error": 0}


@pytest.mark.parametrize(
    "row, field",
    [
        (",SK,,,,,", "name"),
        (f"{'x' * 121},SK,,,,,", "name"),
        ("Alice,,,,,,", "country"),
        ("Alice,GRM,,,,,", "country"),
        ("Alice,SK,xyz,,,,", "seed"),
        ("Alice,SK,,abc,,,", "start_number"),
        ("Alice,SK,,-1,,,", "start_number"),
        (f"Alice,SK,,,{'x' * 201},,", "mentor_name"),
        ("Alice,SK,,,,not-an-email,", "mentor_email"),
        (f"Alice,SK,,,,,{'x' * 4001}", "members"),
        ("Alice,SK,,,,,,OVERFLOW", "__all__"),
        ("Robonauts,GRM,,,,,", "country"),  # field errors beat update classification
    ],
)
def test_row_errors(league, row, field):
    parsed = _parse(league, row).rows[0]
    assert parsed.action == "error"
    assert field in parsed.errors


def test_upsert_classification_is_per_league(league):
    existing = league.teams.get(name="Robonauts")
    result = _parse(league, "Robonauts,SK,,,,,", "Elsewhere,SK,,,,,", "NewC,JP,,,,,")
    assert [(r.action, r.existing_pk) for r in result.rows] == [
        ("update", existing.pk),
        ("create", None),
        ("create", None),
    ]
    assert result.summary == {"create": 2, "update": 1, "error": 0}


@pytest.mark.parametrize(
    "row, data",
    [
        ("Robonauts,,,,,,", {"mentor_email": ""}),
        ("Robonauts,,,,,new@example.test,", {"mentor_email": "new@example.test"}),
    ],
)
def test_update_rows_allow_blank_required_cells(league, row, data):
    parsed = _parse(league, row).rows[0]
    assert (parsed.action, parsed.errors) == ("update", {})
    assert "country" not in parsed.data
    assert parsed.data["mentor_email"] == data["mentor_email"]


@pytest.mark.parametrize(
    "rows, field",
    [
        (["Alice,SK,,,,,", "Alice,US,,,,,"], "name"),
        (["Alice,SK,,7,,,", "Bob,US,,7,,,"], "start_number"),
    ],
)
def test_within_file_duplicates_flag_every_copy(league, rows, field):
    first, second = _parse(league, *rows).rows
    assert first.action == second.action == "error"
    assert "3" in first.errors[field]
    assert "2" in second.errors[field]


def test_blank_start_numbers_are_not_duplicates(league):
    assert [r.action for r in _parse(league, "Alice,SK,,,,,", "Bob,US,,,,,").rows] == [
        "create",
        "create",
    ]
