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


@pytest.mark.sweep
@pytest.mark.parametrize(
    "body, expected",
    [
        (b"\xff\xfe not utf8 \xff\xfe", "UTF-8"),
        (b"country,seed\n", "Missing columns: name"),
        (b"name,name,country,seed,start_number,mentor_name,mentor_email,members\n", "Duplicate"),
        (_csv(*[f"Team {i},SK,,,,," for i in range(2001)]).getvalue(), "2000"),
        (_csv("Robo\x00nauts,SK,,,,,").getvalue(), "NUL"),
    ],
)
def test_whole_file_errors_short_circuit(league, body, expected):
    result = parse_teams_csv(io.BytesIO(body), league)
    assert result.rows == []
    assert result.summary == EMPTY_SUMMARY
    assert expected in " ".join(result.file_errors)


@pytest.mark.sweep
def test_accepts_2000_rows_and_a_utf8_bom(league):
    assert len(_parse(league, *[f"Team {i:04d},SK,,,,," for i in range(2000)]).rows) == 2000
    result = parse_teams_csv(io.BytesIO(b"\xef\xbb\xbf" + _csv("Alice,SK,,,,,").getvalue()), league)
    assert result.file_errors == []
    assert result.rows[0].data["name"] == "Alice"


@pytest.mark.sweep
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
        "regions": ["slovakia"],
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


@pytest.mark.sweep
def test_upsert_classification_is_per_league(league):
    existing = league.teams.get(name="Robonauts")
    result = _parse(league, "Robonauts,SK,,,,,", "Elsewhere,SK,,,,,", "NewC,JP,,,,,")
    assert [(r.action, r.existing_pk) for r in result.rows] == [
        ("update", existing.pk),
        ("create", None),
        ("create", None),
    ]
    assert result.summary == {"create": 2, "update": 1, "error": 0}


@pytest.mark.sweep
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
    assert "country" not in parsed.data and "regions" not in parsed.data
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


@pytest.mark.sweep
def test_blank_start_numbers_are_not_duplicates(league):
    assert [r.action for r in _parse(league, "Alice,SK,,,,,", "Bob,US,,,,,").rows] == [
        "create",
        "create",
    ]


CONTACT_HEADER = HEADER + ",contact_kind,contact_name,contact_email"


def _parse_contacts(league, *rows, header=CONTACT_HEADER):
    body = header + "\n" + "".join(f"{row}\n" for row in rows)
    return parse_teams_csv(io.BytesIO(body.encode()), league)


@pytest.mark.sweep
def test_contact_lines_attach_to_the_team_row_above(league):
    result = _parse_contacts(
        league,
        "Alice,SK,,,,,,mentor,Pat,PAT@example.test",
        ",,,,,,, member ,,alex@example.test",
        "Bob,US,,,,,,,,",
        ",,,,,,,member,Sam,sam@example.test",
    )
    alice, alex, bob, sam = result.rows
    assert [r.action for r in result.rows] == ["create", "contact", "create", "contact"]
    assert alice.data["contacts"] == [
        {"kind": "mentor", "name": "Pat", "email": "pat@example.test"},
        {"kind": "member", "name": "", "email": "alex@example.test"},
    ]
    assert bob.data["contacts"] == [{"kind": "member", "name": "Sam", "email": "sam@example.test"}]
    assert (alex.data, sam.data) == ({"team": "Alice"}, {"team": "Bob"})
    assert result.summary == {"create": 2, "update": 0, "error": 0}


@pytest.mark.sweep
def test_team_without_contact_lines_keeps_its_contacts(league):
    row = _parse_contacts(league, "Robonauts,,,,,,,,,").rows[0]
    assert row.action == "update"
    assert "contacts" not in row.data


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


@pytest.mark.sweep
def test_country_column_maps_to_the_region_when_regions_is_blank(league):
    row = _parse(league, "Alice,de,,,,,").rows[0]
    assert (row.action, row.errors, row.warnings) == ("create", {}, {})
    assert row.data["regions"] == ["germany"]
    assert "country" not in row.data


@pytest.mark.sweep
def test_country_without_a_region_is_ignored_with_a_warning(league):
    row = _parse(league, "Alice,CZ,,,,,").rows[0]
    assert row.action == "create"
    assert "regions" not in row.data
    assert "CZ" in row.warnings["country"] and "ignored" in row.warnings["country"]


def test_a_nonsense_country_is_ignored_with_a_warning_not_an_error(league):
    row = _parse(league, "Alice,GRM,,,,,").rows[0]
    assert (row.action, row.errors) == ("create", {})
    assert "country" in row.warnings


@pytest.mark.sweep
def test_country_is_optional_and_the_file_needs_no_country_column(league):
    header = "name,seed,start_number,mentor_name,mentor_email,members"
    parsed = parse_teams_csv(io.BytesIO(f"{header}\nAlice,,,,,\n".encode()), league)
    assert parsed.file_errors == []
    assert parsed.rows[0].warnings == {}


@pytest.mark.sweep
def test_the_regions_column_wins_over_country(league):
    header = HEADER + ",regions"
    parsed = parse_teams_csv(io.BytesIO(f"{header}\nAlice,DE,,,,,,austria\n".encode()), league)
    row = parsed.rows[0]
    assert row.data["regions"] == ["austria"]
    assert "regions column decides" in row.warnings["country"]


@pytest.mark.sweep
def test_minimal_file_with_organization_alias_and_unknown_columns_is_accepted():
    league = LeagueFactory(tournament__region="germany")
    body = b"Team Name,organization,city\nAlice,Gymnasium Nord,Berlin\n"
    # "Team Name" is not an alias; only a ``name`` column is needed.
    assert "name" in " ".join(parse_teams_csv(io.BytesIO(body), league).file_errors)
    body = b"name,organization,city\nAlice,Gymnasium Nord,Berlin\n"
    result = parse_teams_csv(io.BytesIO(body), league)
    assert result.file_errors == []
    assert result.summary == {"create": 1, "update": 0, "error": 0}
    row = result.rows[0]
    assert row.data["organizations"] == ["Gymnasium Nord"]
    assert "country" not in row.data
    assert "city" in result.file_warnings[0]


@pytest.mark.sweep
def test_unknown_column_does_not_turn_a_contact_line_into_a_team():
    league = LeagueFactory(tournament__region="germany")
    body = (
        b"name,contact_kind,contact_name,contact_email,note\n"
        b"Alice,mentor,Ann,ann@example.org,x\n"
        b",member,Bo,bo@example.org,y\n"
    )
    result = parse_teams_csv(io.BytesIO(body), league)
    assert [r.action for r in result.rows] == ["create", "contact"]
