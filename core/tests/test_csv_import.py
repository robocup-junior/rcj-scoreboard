import io

import pytest

from core.teams.csv_import import parse_teams_csv
from core.tests.factories import LeagueFactory, TeamFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db

HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"
EMPTY_SUMMARY = {"create": 0, "update": 0, "error": 0}


def _csv(*rows: str) -> io.BytesIO:
    return io.BytesIO((HEADER + "\n" + "".join(f"{row}\n" for row in rows)).encode())


def build_league():
    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts")
    TeamFactory(league=LeagueFactory(), name="Elsewhere")
    return league


world = module_world(build_league)


@pytest.fixture
def league(world):
    return world


def _parse(league, *rows):
    return parse_teams_csv(_csv(*rows), league)


@pytest.mark.parametrize(
    "row, field",
    [
        (",SK,,,,,", "name"),
        (f"{'x' * 121},SK,,,,,", "name"),
        ("Alice,SK,xyz,,,,", "seed"),
        ("Alice,SK,,abc,,,", "start_number"),
        ("Alice,SK,,-1,,,", "start_number"),
        (f"Alice,SK,,,{'x' * 201},,", "mentor_name"),
        ("Alice,SK,,,,not-an-email,", "mentor_email"),
        (f"Alice,SK,,,,,{'x' * 4001}", "members"),
        ("Alice,SK,,,,,,OVERFLOW", "__all__"),
        ("Robonauts,SK,xyz,,,,", "seed"),  # field errors beat update classification
    ],
)
def test_row_errors(league, row, field):
    parsed = _parse(league, row).rows[0]
    assert parsed.action == "error"
    assert field in parsed.errors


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


CONTACT_HEADER = HEADER + ",contact_kind,contact_name,contact_email"


def _parse_contacts(league, *rows, header=CONTACT_HEADER):
    body = header + "\n" + "".join(f"{row}\n" for row in rows)
    return parse_teams_csv(io.BytesIO(body.encode()), league)


@pytest.mark.parametrize(
    "rows, index, errors",
    [
        (
            [",,,,,,,member,Pat,pat@example.test", "Alice,SK,,,,,,,,"],
            0,
            {"__all__": "Contact line before any team row."},
        ),
        (
            ["Alice,SK,,,,,,,,", ",,,,,,,,,"],
            1,
            {"__all__": "Row has neither team nor contact data."},
        ),
        (
            ["Alice,SK,,,,,,,,", ",,,,,,,coach,Pat,pat@example.test"],
            1,
            {"contact": "choose mentor or member."},
        ),
        (
            ["Alice,SK,,,,,,,,", ",,,,,,,member,Pat,"],
            1,
            {"contact": "email: This field cannot be blank."},
        ),
        (
            ["Alice,SK,,,,,,mentor,Pat,pat@example.test", ",,,,,,,member,,PAT@example.test"],
            1,
            {"contact": "duplicate email pat@example.test for this team."},
        ),
    ],
)
def test_contact_line_errors(league, rows, index, errors):
    result = _parse_contacts(league, *rows)
    assert result.rows[index].action == "error"
    assert result.rows[index].errors == errors
    assert result.summary["error"] == 1


def test_contacts_cell_and_contact_lines_do_not_mix(league):
    result = _parse_contacts(
        league,
        'Alice,SK,,,,,,,,,"member | Pat | pat@example.test"',
        ",,,,,,,member,Sam,sam@example.test,",
        header=CONTACT_HEADER + ",contacts",
    )
    alice, sam = result.rows
    assert alice.action == "error"
    assert alice.errors == {"contacts": "Use the contacts cell or contact lines, not both."}
    assert sam.action == "contact"


def test_contact_lines_are_capped_per_team(league):
    lines = [f",,,,,,,member,,m{i}@example.test" for i in range(101)]
    alice = _parse_contacts(league, "Alice,SK,,,,,,,,", *lines).rows[0]
    assert alice.errors == {"contacts": "At most 100 contacts per team."}


def test_old_region_header_is_read_as_regions(league):
    body = f"{HEADER},region\nNew Team,SK,,,,,,Germany\n".encode()
    (row,) = parse_teams_csv(io.BytesIO(body), league).rows
    assert (row.errors, row.data["regions"]) == ({}, ["germany"])


def test_old_region_header_next_to_regions_is_a_duplicate(league):
    body = f"{HEADER},region,regions\nNew Team,SK,,,,,,Germany,Austria\n".encode()
    assert "Duplicate" in " ".join(parse_teams_csv(io.BytesIO(body), league).file_errors)


# --- the old country column (Q-COUNTRY): read as a region, never stored -----------------------


def test_a_nonsense_country_is_ignored_with_a_warning_not_an_error(league):
    row = _parse(league, "Alice,GRM,,,,,").rows[0]
    assert (row.action, row.errors) == ("create", {})
    assert "country" in row.warnings
