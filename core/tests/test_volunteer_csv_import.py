import csv
import io

import pytest

from core.people.csv_import import (
    COLUMN_ORDER,
    _name_key,
    csv_template,
    parse_volunteers_csv,
)
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    VolunteerEventFactory,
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
    RoleFactory(tournament=tournament, league=vocabulary["soccer"], name="Line Judge")
    return vocabulary["desk"]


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
    volunteer = PersonFactory(tournament=tournament, **existing)
    parsed_row = _parse(tournament, {**PERSON, **row}).rows[0]
    assert (parsed_row.action, parsed_row.existing_pk) == ("update", volunteer.pk)


def test_volunteers_from_another_tournament_are_not_matched(tournament):
    PersonFactory(email="ada@example.org")  # different tournament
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
        PersonFactory(tournament=tournament, **kwargs)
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
        PersonFactory(tournament=tournament, **existing)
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
            PersonFactory(tournament=tournament, email="other@example.org", user=user)
    _, row = _roles_cell(tournament, roles, email=email)
    assert row.action == expected
    assert error in row.errors.get("assigned_roles", "")


def test_builtin_labels_resolve_to_builtin_tokens_case_insensitively(tournament, more_roles):
    parsed, row = _roles_cell(
        tournament, "rescue JUDGE;soccer: robot INSPECTOR;Desk", email="a@example.org"
    )
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == [
        "rescue.judge",
        "soccer.inspector",
        "",
    ]
    assert parsed.summary["new_roles"] == 0, "built-in roles exist everywhere: never created"


@pytest.mark.parametrize("email", ["a@example.org", ""], ids=["with email", "no email"])
@pytest.mark.parametrize("name", ["Referee", "REFEREE"])
def test_referee_imports_as_the_referee_role_with_or_without_an_email(
    tournament, vocabulary, name, email
):
    from core.people.service import referee_role

    parsed, row = _roles_cell(tournament, name, email=email)
    assert row.errors == {} and row.action == "create"
    (spec,) = row.data["assigned_role_specs"]
    assert (spec["pk"], spec["builtin"]) == (referee_role(tournament).pk, "")
    assert parsed.summary["new_roles"] == 0


def test_the_former_scorekeeper_name_is_no_built_in_any_more(tournament, vocabulary):
    parsed, row = _roles_cell(tournament, "Scorekeeper", email="a@example.org")
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == [""]
    assert parsed.summary["new_roles"] == 1, "an ordinary name: the import creates that role"


def test_a_renamed_built_in_imports_under_its_name_as_the_built_in(tournament, vocabulary):
    from core.people.service import permission_role

    keeper = permission_role(tournament, "soccer.inspector")
    keeper.name = "Score desk"
    keeper.save(update_fields=["name"])
    parsed, row = _roles_cell(tournament, "score DESK", email="a@example.org")
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == ["soccer.inspector"]
    assert parsed.summary["new_roles"] == 0, "no custom role named like a built-in one"
    _, row = _roles_cell(tournament, "SOC · Score desk")
    assert "'Score desk' is a built-in role" in row.errors["assigned_roles"]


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
    general = RoleFactory(tournament=tournament, league=None, name=name)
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
    assert parsed.summary == {
        "create": 0,
        "update": 0,
        "error": 1,
        "new_roles": 0,
        "staff_grants": 0,
        "new_accounts": 0,
        "emails": 0,
    }


def test_choice_labels_are_accepted_as_well_as_values(tournament):
    row = _parse(
        tournament, {**PERSON, "english_proficiency": "Fluent", "gender": "Female", "age": "31"}
    ).rows[0]
    assert row.data["english_proficiency"] == "fluent"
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


HEADER = ",".join(COLUMN_ORDER)


def _csv(*rows: dict, header: str = HEADER) -> io.BytesIO:
    """Compatibility wrapper for the shared uploaded CSV factory."""
    return volunteer_csv(*rows, header=header)


@pytest.fixture
def vocabulary(tournament):
    """Leagues are the tournament's own; only roles and events are volunteer-owned."""
    rescue = LeagueFactory(tournament=tournament, name="Rescue", abbrev="RES", order=1)
    soccer = LeagueFactory(tournament=tournament, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": RoleFactory(tournament=tournament, league=rescue, name="Maze Judge"),
        "line": RoleFactory(tournament=tournament, league=rescue, name="Line Judge"),
        "timekeeper": RoleFactory(tournament=tournament, league=soccer, name="Timekeeper"),
        "desk": RoleFactory(tournament=tournament, league=None, name="Desk"),
        "event": VolunteerEventFactory(tournament=tournament, name="RoboCup Bordeaux", year=2023),
    }


def test_nul_byte_is_a_whole_file_error(tournament):
    parsed = parse_volunteers_csv(_csv({"first_name": "Ada\x00", "last_name": "L"}), tournament)
    assert parsed.rows == []
    assert "NUL" in parsed.file_errors[0]


def test_name_key_keeps_first_and_last_name_apart():
    assert _name_key("Ada\x00Byron", "King") != _name_key("Ada", "Byron\x00King")
    assert _name_key(" Ada ", "LOVELACE") == _name_key("ada", "lovelace")


def test_missing_columns_are_a_file_error(tournament):
    parsed = parse_volunteers_csv(_csv(header="first_name,last_name"), tournament)
    assert parsed.rows == []
    assert "Missing columns" in parsed.file_errors[0]
    assert "country" in parsed.file_errors[0]


def test_unexpected_and_duplicate_columns_are_file_errors(tournament):
    parsed = parse_volunteers_csv(_csv(header=f"{HEADER},shoe_size"), tournament)
    assert parsed.file_errors == ["Unexpected columns: shoe_size"]

    parsed = parse_volunteers_csv(_csv(header=f"{HEADER},country"), tournament)
    assert parsed.file_errors == ["Duplicate column(s): country"]


def test_non_utf8_file_is_rejected(tournament):
    parsed = parse_volunteers_csv(io.BytesIO(b"\xff\xfe first_name"), tournament)
    assert parsed.file_errors == ["File is not valid UTF-8."]


def test_row_cap_is_enforced(tournament, monkeypatch):
    monkeypatch.setattr("core.teams.csv_import.MAX_ROWS", 2)
    rows = [{"first_name": f"A{i}", "last_name": "B"} for i in range(3)]
    parsed = parse_volunteers_csv(_csv(*rows), tournament)
    assert parsed.rows == []
    assert "Too many rows (3)" in parsed.file_errors[0]


def test_email_match_classifies_as_update_case_insensitively(tournament):
    existing = PersonFactory(tournament=tournament, email="ada@example.org")
    parsed = parse_volunteers_csv(
        _csv({"first_name": "Ada", "last_name": "L", "email": "ADA@Example.ORG"}), tournament
    )
    row = parsed.rows[0]
    assert (row.action, row.existing_pk) == ("update", existing.pk)
    assert parsed.summary == {
        "create": 0,
        "update": 1,
        "error": 0,
        "new_roles": 0,
        "staff_grants": 0,
        "new_accounts": 0,
        "emails": 0,
    }


def test_name_match_is_used_when_the_email_cell_is_empty(tournament):
    existing = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", email=""
    )
    parsed = parse_volunteers_csv(_csv({"first_name": "ada", "last_name": "LOVELACE"}), tournament)
    assert (parsed.rows[0].action, parsed.rows[0].existing_pk) == ("update", existing.pk)


def test_the_id_matches_even_when_the_name_and_email_changed(tournament):
    existing = PersonFactory(
        tournament=tournament, external_id="42", first_name="Ada", email="ada@example.org"
    )
    parsed = parse_volunteers_csv(
        _csv(
            {"id": "42", "first_name": "Augusta", "last_name": "King", "email": "new@example.org"}
        ),
        tournament,
    )
    row = parsed.rows[0]
    assert (row.action, row.existing_pk) == ("update", existing.pk)
    assert row.data["external_id"] == "42"


def test_an_unknown_id_with_a_known_email_is_flagged_at_preview(tournament):
    """A new id is a new person, so the email clash is caught before confirm, not during."""
    PersonFactory(tournament=tournament, external_id="", email="ada@example.org")
    parsed = parse_volunteers_csv(
        _csv({"id": "99", "first_name": "Ada", "last_name": "L", "email": "ada@example.org"}),
        tournament,
    )
    row = parsed.rows[0]
    assert row.action == "error"
    assert "email" in row.errors


def test_ambiguous_name_pair_is_a_row_error(tournament):
    for _ in range(2):
        PersonFactory(tournament=tournament, first_name="Ada", last_name="Lovelace", email="")
    parsed = parse_volunteers_csv(_csv({"first_name": "Ada", "last_name": "Lovelace"}), tournament)
    row = parsed.rows[0]
    assert row.action == "error"
    assert "add an id or email" in row.errors["last_name"]


def test_an_id_row_and_an_email_row_for_one_existing_person_are_both_flagged(tournament):
    PersonFactory(tournament=tournament, external_id="5", email="ada@example.org")
    parsed = parse_volunteers_csv(
        _csv(
            {"id": "5", "first_name": "Ada", "last_name": "L"},
            {"first_name": "Ada", "last_name": "L", "email": "ADA@example.org"},
        ),
        tournament,
    )
    assert [row.action for row in parsed.rows] == ["error", "error"]
    assert "row(s) 3" in parsed.rows[0].errors["first_name"]
    assert "row(s) 2" in parsed.rows[1].errors["first_name"]


def test_two_new_rows_with_different_ids_but_one_email_are_both_flagged(tournament):
    parsed = parse_volunteers_csv(
        _csv(
            {"id": "1", "first_name": "Ada", "last_name": "L", "email": "ada@example.org"},
            {"id": "2", "first_name": "Ada", "last_name": "L", "email": "Ada@Example.org"},
            {"id": "3", "first_name": "Grace", "last_name": "H", "email": "grace@example.org"},
        ),
        tournament,
    )
    assert [row.action for row in parsed.rows] == ["error", "error", "create"]


def test_a_file_id_differing_only_in_case_updates_the_existing_volunteer(tournament):
    existing = PersonFactory(tournament=tournament, external_id="AB", email="a@example.org")
    parsed = parse_volunteers_csv(
        _csv({"id": "ab", "first_name": "A", "last_name": "B"}), tournament
    )
    row = parsed.rows[0]
    assert row.action == "update"
    assert row.existing_pk == existing.pk


def test_two_rows_sharing_an_id_are_flagged(tournament):
    parsed = parse_volunteers_csv(
        _csv(
            {"id": "7", "first_name": "Ada", "last_name": "L"},
            {"id": "7", "first_name": "Grace", "last_name": "H"},
        ),
        tournament,
    )
    assert [row.action for row in parsed.rows] == ["error", "error"]


def test_two_rows_for_one_person_without_id_or_email_are_both_flagged(tournament):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "Ada", "last_name": "L"}, {"first_name": "ada", "last_name": "l"}),
        tournament,
    )
    assert [row.action for row in parsed.rows] == ["error", "error"]
    assert "row(s) 3" in parsed.rows[0].errors["first_name"]


def test_a_staff_role_for_a_known_active_account_is_accepted(tournament, vocabulary):
    UserFactory(email="ada@example.org")
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "email": "ada@example.org",
                "assigned_roles": "Rescue judge",
            }
        ),
        tournament,
    )
    assert parsed.rows[0].action == "create"


def test_overlong_preferences_are_a_row_error(tournament):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "Ada", "last_name": "L", "preferences": "x" * 1001}), tournament
    )
    assert parsed.rows[0].action == "error"
    assert "preferences" in parsed.rows[0].errors


def test_a_league_qualified_builtin_label_is_a_row_error(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "RES · Rescue judge"}),
        tournament,
    )
    assert parsed.rows[0].action == "error"
    assert "built-in" in parsed.rows[0].errors["assigned_roles"]


def test_a_new_volunteer_given_a_staff_role_needs_an_email(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {"first_name": "A", "last_name": "B", "assigned_roles": "Rescue judge"},
            {"first_name": "C", "last_name": "D", "assigned_roles": "Referee"},
        ),
        tournament,
    )
    assert [row.action for row in parsed.rows] == ["error", "create"]
    assert "email" in parsed.rows[0].errors["assigned_roles"]
    # The referee role grants nothing, so it needs no account: an e-mail-less row is accepted.
    assert parsed.rows[1].errors == {}


def test_a_staff_role_for_a_deactivated_account_is_a_row_error(tournament, vocabulary):
    UserFactory(email="gone@example.org", is_active=False)
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "email": "GONE@example.org",
                "assigned_roles": "Rescue judge",
            },
            # Not a staff role, so the account is never touched.
            {
                "first_name": "C",
                "last_name": "D",
                "email": "gone@example.org",
                "assigned_roles": "Desk",
            },
        ),
        tournament,
    )
    assert parsed.rows[0].action == "error"
    assert "deactivated" in parsed.rows[0].errors["assigned_roles"]
    assert parsed.rows[1].action == "create"


def test_a_staff_role_for_an_account_linked_to_another_volunteer_is_a_row_error(
    tournament, vocabulary
):
    account = UserFactory(email="ada@example.org")
    PersonFactory(tournament=tournament, email="other@example.org", user=account)
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "email": "ada@example.org",
                "assigned_roles": "Rescue judge",
            }
        ),
        tournament,
    )
    assert parsed.rows[0].action == "error"
    assert "already linked" in parsed.rows[0].errors["assigned_roles"]


def test_a_hyphen_inside_a_role_name_is_not_a_league_qualifier(tournament, vocabulary):
    setup = RoleFactory(tournament=tournament, league=None, name="Set-up crew")
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "Set-up crew"}), tournament
    )
    assert parsed.rows[0].errors == {}
    assert [s["pk"] for s in parsed.rows[0].data["assigned_role_specs"]] == [setup.pk]


def test_an_exact_general_role_name_wins_over_a_league_label(tournament, vocabulary):
    general = RoleFactory(tournament=tournament, league=None, name="RES Maze Judge")
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "RES Maze Judge"}),
        tournament,
    )
    assert [s["pk"] for s in parsed.rows[0].data["assigned_role_specs"]] == [general.pk]


def test_an_unknown_role_is_queued_for_creation_not_rejected(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "assigned_roles": "Rescue · Ramp Judge;Runner",
            }
        ),
        tournament,
    )
    row = parsed.rows[0]
    assert row.action == "create"
    assert row.errors == {}
    assert row.data["assigned_role_specs"] == [
        {"pk": None, "builtin": "", "league_pk": vocabulary["rescue"].pk, "name": "Ramp Judge"},
        # No league qualifier means a general role.
        {"pk": None, "builtin": "", "league_pk": None, "name": "Runner"},
    ]
    assert parsed.summary["new_roles"] == 2


def test_the_same_new_role_in_two_rows_counts_once(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {"first_name": "A", "last_name": "B", "assigned_roles": "Runner"},
            {"first_name": "C", "last_name": "D", "assigned_roles": "runner"},
        ),
        tournament,
    )
    assert parsed.summary["new_roles"] == 1


def test_a_new_role_under_an_unknown_league_is_still_an_error(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "Curling · Sweeper"}),
        tournament,
    )
    assert parsed.rows[0].action == "error"
    assert "Unknown league" in parsed.rows[0].errors["assigned_roles"]


def test_bare_role_name_shared_by_two_leagues_is_ambiguous(tournament, vocabulary):
    RoleFactory(tournament=tournament, league=vocabulary["soccer"], name="Maze Judge")
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "Maze Judge"}), tournament
    )
    assert "Ambiguous role" in parsed.rows[0].errors["assigned_roles"]
    assert parsed.rows[0].action == "error"


def test_repeated_entry_in_one_list_is_an_error(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "Desk;desk"}),
        tournament,
    )
    assert "Repeated role" in parsed.rows[0].errors["assigned_roles"]


def test_unknown_event_points_at_the_setup_page(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "experience": "RoboCup Nowhere (1999)",
            }
        ),
        tournament,
    )
    errors = parsed.rows[0].errors
    assert parsed.rows[0].action == "error"
    assert "Unknown past tournament" in errors["experience"]
    assert "Setup" in errors["experience"]


def test_the_template_makes_host_typed_names_spreadsheet_safe(tournament):
    LeagueFactory(tournament=tournament, name="=HYPERLINK(1)", abbrev="X", order=1)
    VolunteerEventFactory(tournament=tournament, name="@SUM(1)", year=2024)
    header, example = csv.reader(io.StringIO(csv_template(tournament)))
    cells = dict(zip(header, example, strict=True))
    assert cells["assigned_roles"] == "'=HYPERLINK(1) · Maze Judge"
    assert cells["experience"] == "'@SUM(1) (2024)"


def test_the_template_with_formula_like_names_parses_back_to_the_same_league_and_event(
    tournament,
):
    league = LeagueFactory(tournament=tournament, name="-Line", abbrev="LN", order=1)
    role = RoleFactory(tournament=tournament, league=league, name="Maze Judge")
    event = VolunteerEventFactory(tournament=tournament, name="@Cup", year=2024)
    template = csv_template(tournament)
    assert "'-Line" in template  # still guarded for spreadsheets

    parsed = parse_volunteers_csv(io.BytesIO(template.encode("utf-8")), tournament)
    assert parsed.file_errors == []
    assert parsed.rows[0].errors == {}
    assert [spec["pk"] for spec in parsed.rows[0].data["assigned_role_specs"]] == [role.pk]
    assert parsed.rows[0].data["experience_pks"] == [event.pk]


def test_the_template_parses_even_without_leagues_or_events(tournament):
    parsed = parse_volunteers_csv(io.BytesIO(csv_template(tournament).encode("utf-8")), tournament)
    assert parsed.file_errors == []
    assert parsed.rows[0].errors == {}
    # Nothing to reference but the example general role, which the import would create.
    assert parsed.summary["new_roles"] == 1


def test_a_league_qualified_referee_name_is_a_row_error(tournament, vocabulary):
    from core.people.service import referee_role

    referee_role(tournament)
    _, row = _roles_cell(tournament, "SOC · Referee")
    assert "'Referee' is a built-in role" in row.errors["assigned_roles"]
