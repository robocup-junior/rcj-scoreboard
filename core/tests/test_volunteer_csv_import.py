import io

import pytest

from core.csv_import_volunteer import COLUMN_ORDER, csv_template, parse_volunteers_csv
from core.tests.factories import (
    UserFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    volunteer_csv,
)

pytestmark = pytest.mark.django_db

PERSON = {"first_name": "A", "last_name": "B"}


def _parse(tournament, *rows):
    return parse_volunteers_csv(volunteer_csv(*rows), tournament)


def _roles_cell(tournament, cell, **person):
    parsed = _parse(tournament, {**PERSON, **person, "assigned_roles": cell})
    return parsed, parsed.rows[0]


@pytest.fixture
def more_roles(tournament, vocabulary):
    """A general role, and a bare name ("Line Judge") that two leagues share."""
    VolunteerRoleFactory(tournament=tournament, league=vocabulary["rescue"], name="Line Judge")
    VolunteerRoleFactory(tournament=tournament, league=vocabulary["soccer"], name="Line Judge")
    return VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")


def test_a_wrong_header_is_a_file_error(tournament):
    parsed = parse_volunteers_csv(volunteer_csv(header="first_name,last_name"), tournament)
    assert parsed.rows == []
    assert "Missing columns" in parsed.file_errors[0]


@pytest.mark.parametrize(
    ("existing", "row"),
    [
        pytest.param({"email": "ada@example.org"}, {"email": "ADA@Example.ORG"}, id="email"),
        pytest.param(
            {"first_name": "Ada", "last_name": "Lovelace", "email": ""},
            {"first_name": "ada", "last_name": "LOVELACE"},
            id="name when the email cell is empty",
        ),
        pytest.param(
            {"external_id": "AB", "first_name": "Ada", "email": "ada@example.org"},
            {"id": "ab", "first_name": "Augusta", "last_name": "King", "email": "new@example.org"},
            id="id, whatever the name and email now are",
        ),
    ],
)
def test_a_row_updates_the_volunteer_it_matches(tournament, existing, row):
    volunteer = VolunteerFactory(tournament=tournament, **existing)
    parsed_row = _parse(tournament, {**PERSON, **row}).rows[0]
    assert (parsed_row.action, parsed_row.existing_pk) == ("update", volunteer.pk)


def test_volunteers_from_another_tournament_are_not_matched(tournament):
    VolunteerFactory(email="ada@example.org")  # different tournament
    assert _parse(tournament, {**PERSON, "email": "ada@example.org"}).rows[0].action == "create"


@pytest.mark.parametrize(
    ("existing", "row", "field"),
    [
        pytest.param(
            [{"external_id": "", "email": "ada@example.org"}],
            {"id": "99", "email": "ada@example.org"},
            "email",
            id="unknown id with a known email: a new person who would clash",
        ),
        pytest.param(
            [{"first_name": "Ada", "last_name": "Lovelace", "email": ""}] * 2,
            {"first_name": "Ada", "last_name": "Lovelace"},
            "last_name",
            id="name shared by two volunteers",
        ),
    ],
)
def test_an_unresolvable_match_is_a_row_error(tournament, existing, row, field):
    for kwargs in existing:
        VolunteerFactory(tournament=tournament, **kwargs)
    parsed_row = _parse(tournament, {**PERSON, **row}).rows[0]
    assert parsed_row.action == "error"
    assert field in parsed_row.errors


@pytest.mark.parametrize(
    ("existing", "rows", "actions"),
    [
        pytest.param(
            {"external_id": "5", "email": "ada@example.org"},
            [{"id": "5"}, {"email": "ADA@example.org"}],
            ["error", "error"],
            id="an id row and an email row for one existing person",
        ),
        pytest.param(
            None,
            [
                {"id": "1", "email": "ada@example.org"},
                {"id": "2", "email": "Ada@Example.org"},
                {"id": "3", "email": "grace@example.org"},
            ],
            ["error", "error", "create"],
            id="different ids, one email",
        ),
        pytest.param(None, [{"id": "7"}, {"id": "7"}], ["error", "error"], id="one id twice"),
        pytest.param(
            None,
            [{"first_name": "Ada"}, {"first_name": "ada"}],
            ["error", "error"],
            id="no id or email, same name",
        ),
    ],
)
def test_rows_for_one_person_in_the_same_file_are_all_flagged(tournament, existing, rows, actions):
    if existing:
        VolunteerFactory(tournament=tournament, **existing)
    parsed = _parse(tournament, *({**PERSON, **row} for row in rows))
    assert [row.action for row in parsed.rows] == actions
    for row in parsed.rows:
        assert ("first_name" in row.errors) == (row.action == "error")


@pytest.mark.parametrize(
    ("account", "linked", "email", "roles", "expected", "error"),
    [
        pytest.param({}, False, "ada@example.org", "Rescue judge", "create", "", id="active"),
        pytest.param(None, False, "", "Rescue judge", "error", "email", id="no email"),
        pytest.param(
            {"is_active": False},
            False,
            "ADA@example.org",
            "Rescue judge",
            "error",
            "deactivated",
            id="deactivated",
        ),
        pytest.param(
            {"is_active": False}, False, "ada@example.org", "Desk", "create", "", id="custom only"
        ),
        pytest.param(
            {}, True, "ada@example.org", "Rescue judge", "error", "already linked", id="linked"
        ),
    ],
)
def test_a_new_volunteers_staff_role_needs_a_usable_account(
    tournament, more_roles, account, linked, email, roles, expected, error
):
    if account is not None:
        user = UserFactory(email="ada@example.org", **account)
        if linked:
            VolunteerFactory(tournament=tournament, email="other@example.org", user=user)
    _, row = _roles_cell(tournament, roles, email=email)
    assert row.action == expected
    assert error in row.errors.get("assigned_roles", "")


def test_builtin_labels_resolve_to_builtin_tokens_case_insensitively(tournament, more_roles):
    parsed, row = _roles_cell(tournament, "rescue JUDGE;Scorekeeper;Desk", email="a@example.org")
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == [
        "rescue.judge",
        "soccer.scorekeeper",
        "",
    ]
    assert parsed.summary["new_roles"] == 0, "built-in roles exist everywhere: never created"


@pytest.mark.parametrize(
    ("cell", "error"),
    [
        ("RES · Rescue judge", "built-in"),
        ("Curling · Sweeper", "Unknown league"),
        ("Line Judge", "Ambiguous role"),
        ("Desk;desk", "Repeated role"),
    ],
)
def test_a_bad_role_entry_is_a_row_error(tournament, more_roles, cell, error):
    _, row = _roles_cell(tournament, cell)
    assert row.action == "error"
    assert error in row.errors["assigned_roles"]


@pytest.mark.parametrize(
    "spelling",
    [
        "Rescue · Maze Judge",
        "Rescue - Maze Judge",
        "Rescue/Maze Judge",
        "RES Maze Judge",
        "Maze Judge",
    ],
)
def test_every_accepted_role_spelling_resolves(tournament, vocabulary, spelling):
    _, row = _roles_cell(tournament, spelling)
    assert row.errors == {}
    assert [s["pk"] for s in row.data["assigned_role_specs"]] == [vocabulary["maze"].pk]


@pytest.mark.parametrize(
    "name", ["Set-up crew", "RES Maze Judge"], ids=["inner hyphen", "label lookalike"]
)
def test_an_exact_general_role_name_is_never_split_or_read_as_a_league_label(
    tournament, vocabulary, name
):
    general = VolunteerRoleFactory(tournament=tournament, league=None, name=name)
    _, row = _roles_cell(tournament, name)
    assert [s["pk"] for s in row.data["assigned_role_specs"]] == [general.pk]


def test_unknown_roles_are_queued_for_creation_once_not_rejected(tournament, vocabulary):
    parsed = _parse(
        tournament,
        {**PERSON, "assigned_roles": "Rescue · Ramp Judge;Runner"},
        {"first_name": "C", "last_name": "D", "assigned_roles": "runner"},
    )
    row = parsed.rows[0]
    assert row.action == "create"
    assert row.data["assigned_role_specs"] == [
        {"pk": None, "builtin": "", "league_pk": vocabulary["rescue"].pk, "name": "Ramp Judge"},
        # No league qualifier means a general role.
        {"pk": None, "builtin": "", "league_pk": None, "name": "Runner"},
    ]
    assert parsed.summary["new_roles"] == 2, "'Runner' in two rows is one role"


def test_event_matches_with_and_without_the_year(tournament, vocabulary):
    parsed = _parse(
        tournament,
        {**PERSON, "experience": "RoboCup Bordeaux (2023)"},
        {"first_name": "C", "last_name": "D", "experience": "robocup bordeaux"},
    )
    assert [r.data["experience_pks"] for r in parsed.rows] == [[vocabulary["event"].pk]] * 2


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("gender", "alien"),
        ("age", "nine"),
        ("age", "9"),
        ("country", "XX"),
        ("email", "not-an-email"),
        ("first_name", ""),
        ("experience", "RoboCup Nowhere (1999)"),
        ("preferences", "x" * 1001),
    ],
)
def test_bad_values_error_but_keep_the_row_renderable(tournament, column, value):
    parsed = _parse(tournament, {**PERSON, column: value})
    row = parsed.rows[0]
    assert row.action == "error"
    assert column in row.errors
    # The preview renders row.data, so it must survive the error path.
    assert row.data["last_name"] == "B"
    assert parsed.summary == {"create": 0, "update": 0, "error": 1, "new_roles": 0}


def test_choice_labels_are_accepted_as_well_as_values(tournament):
    row = _parse(tournament, {**PERSON, "gender": "Female", "age": "31"}).rows[0]
    assert row.data["gender"] == "female"
    assert row.data["age"] == 31


@pytest.mark.parametrize("configured", [True, False], ids=["with leagues", "bare tournament"])
def test_the_downloadable_template_parses_against_its_own_tournament(
    request, tournament, configured
):
    if configured:
        maze = request.getfixturevalue("vocabulary")["maze"]
    template = csv_template(tournament)
    assert template.splitlines()[0] == ",".join(COLUMN_ORDER)

    parsed = parse_volunteers_csv(io.BytesIO(template.encode("utf-8")), tournament)
    assert parsed.file_errors == []
    assert parsed.rows[0].errors == {}
    assert parsed.rows[0].action == "create"
    # The example names this tournament's league and role when it has them; without any
    # it asks for a general role the import would create.
    specs = parsed.rows[0].data["assigned_role_specs"]
    assert [spec["pk"] for spec in specs] == ([maze.pk] if configured else [None])
    assert parsed.summary["new_roles"] == (0 if configured else 1)
