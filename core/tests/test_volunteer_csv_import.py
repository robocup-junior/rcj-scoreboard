import csv
import io

import pytest

from core.csv_import_volunteer import (
    COLUMN_ORDER,
    _name_key,
    csv_template,
    parse_volunteers_csv,
)
from core.tests.factories import (
    LeagueFactory,
    UserFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)

pytestmark = pytest.mark.django_db

HEADER = ",".join(COLUMN_ORDER)


def _csv(*rows: dict, header: str = HEADER) -> io.BytesIO:
    """Rows are dicts of column -> cell; unlisted columns are empty."""
    columns = header.split(",")
    lines = [header]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in columns))
    return io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))


@pytest.fixture
def vocabulary(tournament):
    """Leagues are the tournament's own; only roles and events are volunteer-owned."""
    rescue = LeagueFactory(tournament=tournament, name="Rescue", abbrev="RES", order=1)
    soccer = LeagueFactory(tournament=tournament, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": VolunteerRoleFactory(tournament=tournament, league=rescue, name="Maze Judge"),
        "line": VolunteerRoleFactory(tournament=tournament, league=rescue, name="Line Judge"),
        "timekeeper": VolunteerRoleFactory(tournament=tournament, league=soccer, name="Timekeeper"),
        "desk": VolunteerRoleFactory(tournament=tournament, league=None, name="Desk"),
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
    assert "gender" in parsed.file_errors[0]


def test_unexpected_and_duplicate_columns_are_file_errors(tournament):
    parsed = parse_volunteers_csv(_csv(header=f"{HEADER},shoe_size"), tournament)
    assert parsed.file_errors == ["Unexpected columns: shoe_size"]

    parsed = parse_volunteers_csv(_csv(header=f"{HEADER},gender"), tournament)
    assert parsed.file_errors == ["Duplicate column(s): gender"]


def test_non_utf8_file_is_rejected(tournament):
    parsed = parse_volunteers_csv(io.BytesIO(b"\xff\xfe first_name"), tournament)
    assert parsed.file_errors == ["File is not valid UTF-8."]


def test_row_cap_is_enforced(tournament, monkeypatch):
    monkeypatch.setattr("core.csv_import.MAX_ROWS", 2)
    rows = [{"first_name": f"A{i}", "last_name": "B"} for i in range(3)]
    parsed = parse_volunteers_csv(_csv(*rows), tournament)
    assert parsed.rows == []
    assert "Too many rows (3)" in parsed.file_errors[0]


def test_email_match_classifies_as_update_case_insensitively(tournament):
    existing = VolunteerFactory(tournament=tournament, email="ada@example.org")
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
    existing = VolunteerFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", email=""
    )
    parsed = parse_volunteers_csv(_csv({"first_name": "ada", "last_name": "LOVELACE"}), tournament)
    assert (parsed.rows[0].action, parsed.rows[0].existing_pk) == ("update", existing.pk)


def test_the_id_matches_even_when_the_name_and_email_changed(tournament):
    existing = VolunteerFactory(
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
    VolunteerFactory(tournament=tournament, external_id="", email="ada@example.org")
    parsed = parse_volunteers_csv(
        _csv({"id": "99", "first_name": "Ada", "last_name": "L", "email": "ada@example.org"}),
        tournament,
    )
    row = parsed.rows[0]
    assert row.action == "error"
    assert "email" in row.errors


def test_ambiguous_name_pair_is_a_row_error(tournament):
    for _ in range(2):
        VolunteerFactory(tournament=tournament, first_name="Ada", last_name="Lovelace", email="")
    parsed = parse_volunteers_csv(_csv({"first_name": "Ada", "last_name": "Lovelace"}), tournament)
    row = parsed.rows[0]
    assert row.action == "error"
    assert "add an id or email" in row.errors["last_name"]


def test_volunteers_from_another_tournament_are_not_matched(tournament):
    VolunteerFactory(email="ada@example.org")  # different tournament
    parsed = parse_volunteers_csv(
        _csv({"first_name": "Ada", "last_name": "L", "email": "ada@example.org"}), tournament
    )
    assert parsed.rows[0].action == "create"


def test_an_id_row_and_an_email_row_for_one_existing_person_are_both_flagged(tournament):
    VolunteerFactory(tournament=tournament, external_id="5", email="ada@example.org")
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
    existing = VolunteerFactory(tournament=tournament, external_id="AB", email="a@example.org")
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


def test_builtin_labels_resolve_to_builtin_tokens_case_insensitively(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {
                "first_name": "A",
                "last_name": "B",
                "email": "a@example.org",
                "assigned_roles": "rescue JUDGE;Scorekeeper;Desk",
            }
        ),
        tournament,
    )
    row = parsed.rows[0]
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == [
        "rescue.judge",
        "soccer.scorekeeper",
        "",
    ]
    # Built-in roles exist everywhere, so the import never offers to create them.
    assert parsed.summary["new_roles"] == 0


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
    VolunteerFactory(tournament=tournament, email="other@example.org", user=account)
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


@pytest.mark.parametrize(
    "spelling",
    [
        "Rescue · Maze Judge",
        "Rescue - Maze Judge",
        "Rescue/Maze Judge",
        "RES · Maze Judge",
        "RES Maze Judge",
        "Maze Judge",
    ],
)
def test_every_accepted_role_spelling_resolves(tournament, vocabulary, spelling):
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": spelling}), tournament
    )
    assert parsed.rows[0].errors == {}
    assert [s["pk"] for s in parsed.rows[0].data["assigned_role_specs"]] == [vocabulary["maze"].pk]


def test_a_hyphen_inside_a_role_name_is_not_a_league_qualifier(tournament, vocabulary):
    setup = VolunteerRoleFactory(tournament=tournament, league=None, name="Set-up crew")
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "assigned_roles": "Set-up crew"}), tournament
    )
    assert parsed.rows[0].errors == {}
    assert [s["pk"] for s in parsed.rows[0].data["assigned_role_specs"]] == [setup.pk]


def test_an_exact_general_role_name_wins_over_a_league_label(tournament, vocabulary):
    general = VolunteerRoleFactory(tournament=tournament, league=None, name="RES Maze Judge")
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
    VolunteerRoleFactory(tournament=tournament, league=vocabulary["soccer"], name="Maze Judge")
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


def test_event_matches_with_and_without_the_year(tournament, vocabulary):
    parsed = parse_volunteers_csv(
        _csv(
            {"first_name": "A", "last_name": "B", "experience": "RoboCup Bordeaux (2023)"},
            {"first_name": "C", "last_name": "D", "experience": "robocup bordeaux"},
        ),
        tournament,
    )
    assert [r.data["experience_pks"] for r in parsed.rows] == [
        [vocabulary["event"].pk],
        [vocabulary["event"].pk],
    ]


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
    assert "Unknown event" in errors["experience"]
    assert "Setup" in errors["experience"]


@pytest.mark.parametrize(
    ("column", "value", "expected_field"),
    [
        ("gender", "alien", "gender"),
        ("english_proficiency", "perfect", "english_proficiency"),
        ("age", "nine", "age"),
        ("age", "9", "age"),
        ("age", "121", "age"),
        ("country", "XX", "country"),
        ("email", "not-an-email", "email"),
        ("first_name", "", "first_name"),
    ],
)
def test_bad_values_error_but_keep_the_row_renderable(tournament, column, value, expected_field):
    row = {"first_name": "A", "last_name": "B", column: value}
    parsed = parse_volunteers_csv(_csv(row), tournament)
    parsed_row = parsed.rows[0]
    assert parsed_row.action == "error"
    assert expected_field in parsed_row.errors
    # The preview renders row.data, so it must survive the error path.
    assert parsed_row.data["last_name"] == "B"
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
    parsed = parse_volunteers_csv(
        _csv({"first_name": "A", "last_name": "B", "gender": "Female", "age": "31"}), tournament
    )
    assert parsed.rows[0].data["gender"] == "female"
    assert parsed.rows[0].data["age"] == 31


def test_the_downloadable_template_parses_against_its_own_tournament(tournament, vocabulary):
    template = csv_template(tournament)
    assert template.splitlines()[0] == ",".join(COLUMN_ORDER)

    parsed = parse_volunteers_csv(io.BytesIO(template.encode("utf-8")), tournament)
    assert parsed.file_errors == []
    assert parsed.rows[0].errors == {}
    assert parsed.rows[0].action == "create"
    # The example row names this tournament's leagues, so its roles resolve as they are.
    assert [spec["pk"] for spec in parsed.rows[0].data["assigned_role_specs"]] == [
        vocabulary["maze"].pk
    ]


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
    role = VolunteerRoleFactory(tournament=tournament, league=league, name="Maze Judge")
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
