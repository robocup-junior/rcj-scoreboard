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
from tests.facets import facet, run_facets
from tests.helpers import file_errors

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


def facet_a_row_updates_the_volunteer_it_matches(tournament):
    for _id, existing, row in [
        ("email", {"email": "ada@example.org"}, {"email": "ADA@Example.ORG"}),
        (
            "name when the email cell is empty",
            {"first_name": "Ada", "last_name": "Lovelace", "email": ""},
            {"first_name": "ada", "last_name": "LOVELACE"},
        ),
        (
            "name whose umlauts the file writes as two code points",
            {"first_name": "Jürgen", "last_name": "Müller", "email": ""},
            {"first_name": "Ju\u0308rgen", "last_name": "Mu\u0308ller"},
        ),
        (
            "id, whatever the name and email now are",
            {"external_id": "AB", "first_name": "Ada", "email": "ada@example.org"},
            {"id": "ab", "first_name": "Augusta", "last_name": "King", "email": "new@example.org"},
        ),
    ]:
        with facet((_id,)):
            volunteer = PersonFactory(tournament=tournament, **existing)
            parsed_row = _parse(tournament, {**PERSON, **row}).rows[0]
            assert (parsed_row.action, parsed_row.existing_pk) == ("update", volunteer.pk)


def facet_volunteers_from_another_tournament_are_not_matched(tournament):
    PersonFactory(email="ada@example.org")  # different tournament
    assert _parse(tournament, {**PERSON, "email": "ada@example.org"}).rows[0].action == "create"


def facet_an_unresolvable_match_is_a_row_error(tournament):
    for _id, existing, row, field, message in [
        (
            "unknown id with a known email: a new person who would clash",
            [{"external_id": "", "email": "ada@example.org"}],
            {"id": "99", "email": "ada@example.org"},
            "email",
            "",
        ),
        (
            "name shared by two volunteers",
            [{"first_name": "Ada", "last_name": "Lovelace", "email": ""}] * 2,
            {"first_name": "Ada", "last_name": "Lovelace"},
            "last_name",
            "add an id or email",
        ),
    ]:
        with facet((_id,)):
            for kwargs in existing:
                PersonFactory(tournament=tournament, **kwargs)
            parsed_row = _parse(tournament, {**PERSON, **row}).rows[0]
            assert parsed_row.action == "error"
            assert message in parsed_row.errors[field]


def facet_rows_for_one_person_in_the_same_file_are_all_flagged(tournament):
    for _id, existing, rows, actions, pointers in [
        (
            "an id row and an email row for one existing person",
            {"external_id": "5", "email": "ada@example.org"},
            [{"id": "5"}, {"email": "ADA@example.org"}],
            ["error", "error"],
            ["row(s) 3", "row(s) 2"],
        ),
        (
            "different ids, one email",
            None,
            [
                {"id": "1", "email": "ada@example.org"},
                {"id": "2", "email": "Ada@Example.org"},
                {"id": "3", "email": "grace@example.org"},
            ],
            ["error", "error", "create"],
            ["", "", ""],
        ),
        ("one id twice", None, [{"id": "7"}, {"id": "7"}], ["error", "error"], ["", ""]),
        (
            "no id or email, same name",
            None,
            [{"first_name": "Ada"}, {"first_name": "ada"}],
            ["error", "error"],
            ["row(s) 3", ""],
        ),
    ]:
        with facet((_id,)):
            if existing:
                PersonFactory(tournament=tournament, **existing)
            parsed = _parse(tournament, *({**PERSON, **row} for row in rows))
            assert [row.action for row in parsed.rows] == actions
            for row, pointer in zip(parsed.rows, pointers, strict=True):
                assert ("first_name" in row.errors) == (row.action == "error")
                if pointer:
                    assert pointer in row.errors["first_name"]


def facet_a_new_volunteers_staff_role_needs_a_usable_account(tournament, more_roles):
    for _id, account, linked, email, roles, expected, error in [
        ("active", {}, False, "ada@example.org", "Rescue judge", "create", ""),
        ("no email", None, False, "", "Rescue judge", "error", "email"),
        (
            "deactivated",
            {"is_active": False},
            False,
            "ADA@example.org",
            "Rescue judge",
            "error",
            "deactivated",
        ),
        ("custom only", {"is_active": False}, False, "ada@example.org", "Desk", "create", ""),
        ("linked", {}, True, "ada@example.org", "Rescue judge", "error", "already linked"),
    ]:
        with facet((_id,)):
            if account is not None:
                user = UserFactory(email="ada@example.org", **account)
                if linked:
                    PersonFactory(tournament=tournament, email="other@example.org", user=user)
            _, row = _roles_cell(tournament, roles, email=email)
            assert row.action == expected
            assert error in row.errors.get("assigned_roles", "")


def facet_builtin_labels_resolve_to_builtin_tokens_case_insensitively(tournament, more_roles):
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


def facet_referee_imports_as_the_referee_role_with_or_without_an_email(tournament, vocabulary):
    for email in ["a@example.org", ""]:
        for name in ["REFEREE", "Soccer: Referee"]:
            with facet(
                (
                    email,
                    name,
                )
            ):
                from core.people.service import referee_role

                parsed, row = _roles_cell(tournament, name, email=email)
                assert row.errors == {} and row.action == "create"
                (spec,) = row.data["assigned_role_specs"]
                assert (spec["pk"], spec["builtin"]) == (referee_role(tournament).pk, "")
                assert parsed.summary["new_roles"] == 0


def facet_the_former_scorekeeper_name_is_no_built_in_any_more(tournament, vocabulary):
    parsed, row = _roles_cell(tournament, "Scorekeeper", email="a@example.org")
    assert row.errors == {}
    assert [spec["builtin"] for spec in row.data["assigned_role_specs"]] == [""]
    assert parsed.summary["new_roles"] == 1, "an ordinary name: the import creates that role"


def facet_a_renamed_built_in_imports_under_its_name_as_the_built_in(tournament, vocabulary):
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


def facet_a_bad_role_entry_is_a_row_error(tournament, more_roles):
    for cell, error in [
        ("RES · Rescue judge", "built-in"),
        ("Curling · Sweeper", "Unknown league"),
        ("Line Judge", "Ambiguous role"),
        ("Desk;desk", "Repeated role"),
    ]:
        _, row = _roles_cell(tournament, cell)
        assert row.action == "error", cell
        assert error in row.errors["assigned_roles"], cell


def facet_every_accepted_role_spelling_resolves(tournament, vocabulary):
    for spelling in (
        "Rescue · Maze Judge",
        "Rescue - Maze Judge",
        "Rescue/Maze Judge",
        "RES Maze Judge",
        "Maze Judge",
    ):
        _, row = _roles_cell(tournament, spelling)
        assert row.errors == {}, spelling
        assert [s["pk"] for s in row.data["assigned_role_specs"]] == [vocabulary["maze"].pk]


def facet_an_exact_general_role_name_is_never_split_or_read_as_a_league_label(
    tournament, vocabulary
):
    for name in ["Set-up crew", "RES Maze Judge"]:
        with facet((name,)):
            general = RoleFactory(tournament=tournament, league=None, name=name)
            _, row = _roles_cell(tournament, name)
            assert [s["pk"] for s in row.data["assigned_role_specs"]] == [general.pk]


def facet_unknown_roles_are_queued_for_creation_once_not_rejected(tournament, vocabulary):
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


def facet_event_matches_with_and_without_the_year(tournament, vocabulary):
    parsed = _parse(
        tournament,
        {**PERSON, "experience": "RoboCup Bordeaux (2023)"},
        {"first_name": "C", "last_name": "D", "experience": "robocup bordeaux"},
    )
    assert [r.data["experience_pks"] for r in parsed.rows] == [[vocabulary["event"].pk]] * 2


def facet_bad_values_error_but_keep_the_row_renderable(tournament):
    for column, value in [
        ("gender", "alien"),
        ("age", "nine"),
        ("age", "9"),
        ("country", "XX"),
        ("email", "not-an-email"),
        ("first_name", ""),
        ("experience", "RoboCup Nowhere (1999)"),
        ("preferences", "x" * 1001),
    ]:
        parsed = _parse(tournament, {**PERSON, column: value})
        row = parsed.rows[0]
        assert row.action == "error", (column, value)
        assert column in row.errors, (column, value)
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


def facet_choice_labels_are_accepted_as_well_as_values(tournament):
    row = _parse(
        tournament, {**PERSON, "english_proficiency": "Fluent", "gender": "Female", "age": "31"}
    ).rows[0]
    assert row.data["english_proficiency"] == "fluent"
    assert row.data["gender"] == "female"
    assert row.data["age"] == 31


def facet_the_downloadable_template_parses_against_its_own_tournament(request, tournament):
    for configured in [True, False]:
        with facet((configured,)):
            if configured:
                maze = request.getfixturevalue("vocabulary")["maze"]
            template = csv_template(tournament)
            assert template.splitlines()[0] == ",".join(COLUMN_ORDER)

            parsed = parse_volunteers_csv(io.BytesIO(template.encode("utf-8")), tournament)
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


def facet_nul_byte_is_a_whole_file_error(tournament):
    upload = _csv({"first_name": "Ada\x00", "last_name": "L"})
    assert "NUL" in file_errors(parse_volunteers_csv, upload, tournament)[0]


def facet_name_key_keeps_first_and_last_name_apart():
    assert _name_key("Ada\x00Byron", "King") != _name_key("Ada", "Byron\x00King")
    assert _name_key(" Ada ", "LOVELACE") == _name_key("ada", "lovelace")


def facet_missing_columns_are_a_file_error(tournament):
    upload = _csv(header="first_name,last_name")
    (error,) = file_errors(parse_volunteers_csv, upload, tournament)
    assert "Missing columns" in error and "country" in error


def facet_unexpected_and_duplicate_columns_are_file_errors(tournament):
    for column, error in (
        ("shoe_size", "Unexpected columns: shoe_size"),
        ("country", "Duplicate column(s): country"),
    ):
        upload = _csv(header=f"{HEADER},{column}")
        assert file_errors(parse_volunteers_csv, upload, tournament) == [error]


def facet_non_utf8_file_is_rejected(tournament):
    upload = io.BytesIO(b"\xff\xfe first_name")
    assert file_errors(parse_volunteers_csv, upload, tournament) == ["File is not valid UTF-8."]


def facet_row_cap_is_enforced(tournament, monkeypatch):
    rows = [{"first_name": f"A{i}", "last_name": "B"} for i in range(3)]
    with monkeypatch.context() as patch:
        patch.setattr("core.importing.MAX_ROWS", 2)
        (error,) = file_errors(parse_volunteers_csv, _csv(*rows), tournament)
    assert "Too many rows (3)" in error


def facet_unknown_event_points_at_the_setup_page(tournament, vocabulary):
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


def facet_the_template_makes_host_typed_names_spreadsheet_safe(tournament):
    LeagueFactory(tournament=tournament, name="=HYPERLINK(1)", abbrev="X", order=1)
    VolunteerEventFactory(tournament=tournament, name="@SUM(1)", year=2024)
    header, example = csv.reader(io.StringIO(csv_template(tournament)))
    cells = dict(zip(header, example, strict=True))
    assert cells["assigned_roles"] == "'=HYPERLINK(1) · Maze Judge"
    assert cells["experience"] == "'@SUM(1) (2024)"


def facet_the_template_with_formula_like_names_parses_back_to_the_same_league_and_event(
    tournament,
):
    league = LeagueFactory(tournament=tournament, name="-Line", abbrev="LN", order=1)
    role = RoleFactory(tournament=tournament, league=league, name="Maze Judge")
    event = VolunteerEventFactory(tournament=tournament, name="@Cup", year=2024)
    for name in ("-Line", "'-Line"):  # the second has an apostrophe of its own
        league.name = name
        league.save()
        template = csv_template(tournament)
        assert f"'{name}" in template  # still guarded for spreadsheets

        parsed = parse_volunteers_csv(io.BytesIO(template.encode("utf-8")), tournament)
        assert parsed.rows[0].errors == {}
        assert [spec["pk"] for spec in parsed.rows[0].data["assigned_role_specs"]] == [role.pk]
        assert parsed.rows[0].data["experience_pks"] == [event.pk]


def facet_a_league_qualified_referee_name_is_a_row_error(tournament, vocabulary):
    from core.people.service import referee_role

    referee_role(tournament)
    _, row = _roles_cell(tournament, "SOC · Referee")
    assert "'Referee' is a built-in role" in row.errors["assigned_roles"]


def test_the_import_file_resolves_roles_and_events_of_the_tournament(
    tournament, more_roles, vocabulary
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_new_volunteers_staff_role_needs_a_usable_account,
        facet_builtin_labels_resolve_to_builtin_tokens_case_insensitively,
        facet_referee_imports_as_the_referee_role_with_or_without_an_email,
        facet_the_former_scorekeeper_name_is_no_built_in_any_more,
        facet_a_renamed_built_in_imports_under_its_name_as_the_built_in,
        facet_a_bad_role_entry_is_a_row_error,
        facet_every_accepted_role_spelling_resolves,
        facet_an_exact_general_role_name_is_never_split_or_read_as_a_league_label,
        facet_unknown_roles_are_queued_for_creation_once_not_rejected,
        facet_event_matches_with_and_without_the_year,
        facet_unknown_event_points_at_the_setup_page,
        facet_a_league_qualified_referee_name_is_a_row_error,
    )


def test_the_import_file_matches_people_and_checks_values_and_columns(
    tournament, request, monkeypatch
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_row_updates_the_volunteer_it_matches,
        facet_volunteers_from_another_tournament_are_not_matched,
        facet_an_unresolvable_match_is_a_row_error,
        facet_rows_for_one_person_in_the_same_file_are_all_flagged,
        facet_bad_values_error_but_keep_the_row_renderable,
        facet_choice_labels_are_accepted_as_well_as_values,
        facet_the_downloadable_template_parses_against_its_own_tournament,
        facet_nul_byte_is_a_whole_file_error,
        facet_name_key_keeps_first_and_last_name_apart,
        facet_missing_columns_are_a_file_error,
        facet_unexpected_and_duplicate_columns_are_file_errors,
        facet_non_utf8_file_is_rejected,
        facet_row_cap_is_enforced,
        facet_the_template_makes_host_typed_names_spreadsheet_safe,
        facet_the_template_with_formula_like_names_parses_back_to_the_same_league_and_event,
    )
