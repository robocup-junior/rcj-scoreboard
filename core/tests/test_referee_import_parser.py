import datetime
import io
import json
import zoneinfo
from decimal import Decimal

import pytest

from core.referees.csv_import import (
    COLUMNS,
    LEGACY_POSITION_WARNING,
    normalize_name,
    parse_referee_file,
    parse_windows,
)
from core.teams.csv_import import JSON_NUL_ERROR
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import Match
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

# The layout most tests write their rows in; the newer columns have tests of their own.
LATER_COLUMNS = ("past_events", "organizations", "regions", "login_email", "notify_consent")
HEADER = ",".join(c for c in COLUMNS if c not in LATER_COLUMNS)
EMPTY_SUMMARY = {"create": 0, "update": 0, "error": 0}


def _csv(*rows: str, header: str = HEADER) -> io.BytesIO:
    return io.BytesIO((header + "\n" + "".join(f"{row}\n" for row in rows)).encode())


def _parse(tournament, *rows: str, header: str = HEADER, filename: str = "refs.csv"):
    return parse_referee_file(_csv(*rows, header=header), filename, tournament)


def _day(tournament, offset=0) -> str:
    return (tournament.start_date + datetime.timedelta(days=offset)).isoformat()


def _tz(tournament):
    return zoneinfo.ZoneInfo(tournament.timezone)


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


def test_valid_row_creates(tournament, league, vis):
    team = TeamFactory(league=league, name="Robonauts")
    day = _day(tournament)
    result = _parse(
        tournament,
        f'Mia,Schulz,yes,2,IR; VIS,"{day} 09:00-12:00; {day} 13:00-17:00",Robonauts',
    )
    assert result.file_errors == []
    assert result.summary == {"create": 1, "update": 0, "unchanged": 0, "error": 0}
    (row,) = result.rows
    assert (row.row_number, row.action, row.existing_pk, row.errors) == (2, "create", None, {})
    tz = _tz(tournament)
    d = tournament.start_date
    expected_windows = [
        [
            datetime.datetime.combine(d, datetime.time(9), tzinfo=tz).isoformat(),
            datetime.datetime.combine(d, datetime.time(12), tzinfo=tz).isoformat(),
        ],
        [
            datetime.datetime.combine(d, datetime.time(13), tzinfo=tz).isoformat(),
            datetime.datetime.combine(d, datetime.time(17), tzinfo=tz).isoformat(),
        ],
    ]
    assert row.data == {
        "first_name": "Mia",
        "last_name": "Schulz",
        "active": True,
        "experience": "2.0",
        "past_events": None,
        "organizations": [],
        "regions": [],
        "league_ids": [league.pk, vis.pk],
        "windows": expected_windows,
        "conflict_team_ids": [team.pk],
    }
    json.dumps(row.data)  # the confirm step stashes it in the session


def test_existing_name_is_update_case_and_space_insensitive(tournament):
    jonas = RefereeFactory(
        tournament=tournament, person__first_name="Jonas", person__last_name="Weber"
    )
    RefereeFactory(tournament=tournament, person__first_name="Jonas", person__last_name="Wéber")
    result = _parse(tournament, "jonas,  weber,,,,,", "Jonas,Weber2,,,,,")
    first, second = result.rows
    assert (first.action, first.existing_pk) == ("update", jonas.pk)
    assert (second.action, second.existing_pk) == ("create", None)
    assert result.summary == {"create": 1, "update": 1, "unchanged": 0, "error": 0}


def test_accented_name_is_not_the_same_person(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Jonas", person__last_name="Weber")
    (row,) = _parse(tournament, "Jonas,Wéber,,,,,").rows
    assert (row.action, row.existing_pk) == ("create", None)


def test_referee_of_another_tournament_is_not_matched(tournament):
    RefereeFactory(person__first_name="Jonas", person__last_name="Weber")
    (row,) = _parse(tournament, "Jonas,Weber,,,,,").rows
    assert row.action == "create"


def test_two_existing_matches_is_error(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Jonas", person__last_name="Weber")
    RefereeFactory(tournament=tournament, person__first_name="jonas", person__last_name="weber")
    (row,) = _parse(tournament, "Jonas,Weber,,,,,").rows
    assert row.action == "error"
    assert "2 referees" in row.errors["name"]


def test_duplicate_name_in_file_is_error(tournament):
    result = _parse(tournament, "Mia,Schulz,,,,,", "mia,  schulz,,,,,", "Other,Person,,,,,")
    assert [r.action for r in result.rows] == ["error", "error", "create"]
    assert result.rows[0].errors["name"] == "Duplicate of row(s) 3 in this file."
    assert result.summary == {"create": 1, "update": 0, "unchanged": 0, "error": 2}


def test_required_names_and_lengths(tournament):
    result = _parse(tournament, ",Ok,,,,,", "Mia,,,,,,", f"{'x' * 101},Ok,,,,,")
    assert result.rows[0].errors == {"first_name": "Required."}
    assert result.rows[1].errors == {"last_name": "Required."}
    assert "Too long" in result.rows[2].errors["first_name"]


def test_unknown_league_lists_valid_codes(tournament, league, vis):
    (row,) = _parse(tournament, "Mia,Schulz,,,IR; XYZ,,").rows
    assert row.action == "error"
    assert row.errors["eligible_leagues"] == 'unknown league "XYZ". This tournament has IR, VIS'


def test_league_codes_are_case_insensitive_and_deduplicated(tournament, league):
    (row,) = _parse(tournament, "Mia,Schulz,,,ir; IR,,").rows
    assert row.data["league_ids"] == [league.pk]


def test_unknown_or_ambiguous_team(tournament, league, vis):
    TeamFactory(league=league, name="Robonauts")
    TeamFactory(league=league, name="Twins")
    TeamFactory(league=vis, name="Twins")
    TeamFactory(league=LeagueFactory(), name="Elsewhere")
    result = _parse(
        tournament,
        "Mia,Schulz,,,,,Nope",
        "Jon,Doe,,,,,Twins",
        "Eve,Roe,,,,,Elsewhere",
        "Ann,Poe,,,,,robonauts ; Twins x",
    )
    assert result.rows[0].errors["cannot_host"] == 'unknown team "Nope"'
    assert result.rows[1].errors["cannot_host"] == 'ambiguous team "Twins": found in IR, VIS'
    assert result.rows[2].errors["cannot_host"] == 'unknown team "Elsewhere"'
    assert result.rows[3].errors["cannot_host"] == 'unknown team "Twins x"'


def test_team_name_matching_ignores_case_and_spacing(tournament, league):
    team = TeamFactory(league=league, name="Team  Alpha")
    (row,) = _parse(tournament, "Mia,Schulz,,,,,team alpha").rows
    assert row.data["conflict_team_ids"] == [team.pk]


def test_windows_grammar(tournament):
    tz = _tz(tournament)
    day, next_day = _day(tournament), _day(tournament, 1)
    d = tournament.start_date

    def at(offset, hour, minute=0):
        return datetime.datetime.combine(
            d + datetime.timedelta(days=offset), datetime.time(hour, minute), tzinfo=tz
        )

    assert parse_windows(f"{day} 09:00-12:00", tz) == [(at(0, 9), at(0, 12))]
    assert parse_windows(f"{day} 09:00 - 12:00 ;{day} 13:30-17:00;", tz) == [
        (at(0, 9), at(0, 12)),
        (at(0, 13, 30), at(0, 17)),
    ]
    assert parse_windows(f"{day} 22:00 - {next_day} 06:00", tz) == [(at(0, 22), at(1, 6))]
    assert parse_windows(f"{day} 22:00-{next_day} 06:00", tz) == [(at(0, 22), at(1, 6))]
    assert parse_windows("", tz) == []

    with pytest.raises(ValueError, match="ends before it starts"):
        parse_windows(f"{day} 17:00-09:00", tz)
    with pytest.raises(ValueError, match="starts and ends at the same time"):
        parse_windows(f"{day} 09:00-09:00", tz)
    for garbage in (
        "tomorrow morning",
        f"{day} 9am-noon",
        f"{day} 25:00-26:00",
        "2026-02-30 09:00-10:00",
    ):
        with pytest.raises(ValueError, match=r"YYYY-MM-DD HH:MM-HH:MM"):
            parse_windows(garbage, tz)


def test_nonexistent_local_time_is_rejected():
    tz = zoneinfo.ZoneInfo("Europe/Bratislava")  # 2026-03-29 02:00 jumps to 03:00
    with pytest.raises(ValueError, match=r'"2026-03-29 02:30" doesn\'t exist in Europe/Bratislava'):
        parse_windows("2026-03-29 02:30-04:00", tz)
    with pytest.raises(ValueError, match=r'"2026-03-29 02:30" doesn\'t exist'):
        parse_windows("2026-03-29 01:00 - 2026-03-29 02:30", tz)
    # The edges of the gap are real times.
    ((start, end),) = parse_windows("2026-03-29 01:59-03:00", tz)
    assert end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC) == datetime.timedelta(
        minutes=1
    )


def test_overnight_window_across_dst_is_measured_in_real_time():
    tz = zoneinfo.ZoneInfo("Europe/Bratislava")
    ((start, end),) = parse_windows("2026-03-28 22:00 - 2026-03-29 06:00", tz)
    assert end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC) == datetime.timedelta(
        hours=7
    )
    ((start, end),) = parse_windows("2026-10-24 22:00 - 2026-10-25 06:00", tz)
    assert end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC) == datetime.timedelta(
        hours=9
    )


def test_nonexistent_time_surfaces_on_the_row(tournament):
    tournament.timezone = "Europe/Bratislava"
    tournament.start_date = datetime.date(2026, 3, 28)
    tournament.end_date = datetime.date(2026, 3, 30)
    (row,) = _parse(tournament, 'Mia,Schulz,,,,"2026-03-29 02:30-04:00",').rows
    assert row.action == "error"
    assert "doesn't exist in Europe/Bratislava" in row.errors["available_windows"]


def test_window_errors_surface_on_the_row(tournament):
    day = _day(tournament)
    result = _parse(
        tournament,
        f'Mia,Schulz,,,,"{day} 17:00-09:00",',
        "Jon,Doe,,,,garbage,",
        'Eve,Roe,,,,"2000-01-01 09:00-12:00",',
        f'Ann,Poe,,,,"{day} 09:00-12:00",',
    )
    assert "ends before it starts" in result.rows[0].errors["available_windows"]
    assert "YYYY-MM-DD HH:MM-HH:MM" in result.rows[1].errors["available_windows"]
    assert "outside the tournament" in result.rows[2].errors["available_windows"]
    assert result.rows[3].errors == {}


def test_overnight_window_on_last_day_is_allowed(tournament):
    last, after = _day(tournament, 2), _day(tournament, 3)
    (row,) = _parse(tournament, f'Mia,Schulz,,,,"{last} 22:00 - {after} 06:00",').rows
    assert row.errors == {}


def test_blank_active_is_true_and_blank_experience_is_none(tournament):
    (row,) = _parse(tournament, "Mia,Schulz,,,,,").rows
    assert row.data["active"] is True
    assert row.data["experience"] is None
    assert row.data["league_ids"] == row.data["windows"] == row.data["conflict_team_ids"] == []


@pytest.mark.parametrize(
    "cell, expected",
    [("yes", True), ("TRUE", True), ("1", True), ("no", False), ("False", False), ("0", False)],
)
def test_active_values(tournament, cell, expected):
    (row,) = _parse(tournament, f"Mia,Schulz,{cell},,,,").rows
    assert row.data["active"] is expected


def test_bad_active_and_experience(tournament):
    result = _parse(tournament, "Mia,Schulz,maybe,,,,", "Jon,Doe,,5.1,,,", "Eve,Roe,,x,,,")
    assert "yes/no" in result.rows[0].errors["active"]
    assert "from 0 to 5" in result.rows[1].errors["experience"]
    assert "from 0 to 5" in result.rows[2].errors["experience"]


def test_bom_and_trailing_spaces_tolerated(tournament):
    raw = ("﻿" + HEADER.replace(",", " , ") + "\n" + "  Mia , Schulz ,yes, 3 ,,,\n").encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.file_errors == []
    (row,) = result.rows
    assert (row.data["first_name"], row.data["last_name"], row.data["experience"]) == (
        "Mia",
        "Schulz",
        "3.0",
    )


def test_only_required_columns_needed(tournament, league):
    result = parse_referee_file(
        io.BytesIO(b"first_name,last_name\nMia,Schulz\n"), "refs.csv", tournament
    )
    (row,) = result.rows
    assert (row.action, row.errors) == ("create", {})


def test_missing_columns_leave_existing_values_alone_on_update(tournament, league):
    ref = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        active=False,
        experience_level=Decimal("4"),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    avail = RefereeAvailabilityFactory(referee=ref)
    conflict = RefereeTeamConflictFactory(referee=ref, team=TeamFactory(league=league))
    result = parse_referee_file(
        io.BytesIO(b"first_name,last_name\nMia,Schulz\n"), "r.csv", tournament
    )
    (row,) = result.rows
    assert row.action == "unchanged"
    assert row.data["active"] is False
    assert row.data["experience"] == "4.0"
    assert row.data["league_ids"] == [league.pk]
    assert row.data["conflict_team_ids"] == [conflict.team_id]
    assert row.data["windows"] == [
        [
            avail.starts_at.astimezone(_tz(tournament)).isoformat(),
            avail.ends_at.astimezone(_tz(tournament)).isoformat(),
        ]
    ]
    assert row.diff == {}


def test_update_diff_is_human_readable(tournament, league, vis):
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    RefereeAvailabilityFactory(referee=ref)  # 09:00-12:00 on day one
    old_team = TeamFactory(league=league, name="Robonauts")
    TeamFactory(league=vis, name="Zed")
    RefereeTeamConflictFactory(referee=ref, team=old_team)
    day = _day(tournament)
    result = _parse(
        tournament,
        f'Mia,Schulz,,,VIS,"{day} 09:00-12:00; {day} 13:00-17:00",Zed',
    )
    (row,) = result.rows
    assert row.action == "update"
    assert row.diff == {
        "eligible_leagues": "IR → VIS",
        "available_windows": f"{day} 09:00-12:00 → {day} 09:00-12:00, {day} 13:00-17:00",
        "cannot_host": "Robonauts (IR) → Zed (VIS)",
    }


def test_diff_omits_unchanged_and_shows_none(tournament, league):
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    (row,) = _parse(tournament, "Mia,Schulz,,,IR,,").rows
    assert row.diff == {}
    ref2 = RefereeFactory(tournament=tournament, person__first_name="Jon", person__last_name="Doe")
    RefereeLeagueEligibilityFactory(referee=ref2, league=league)
    (row,) = _parse(tournament, "Jon,Doe,,,,,").rows
    assert row.diff == {"eligible_leagues": "IR → (none)"}


def test_semicolon_separated_file_gives_one_file_error(tournament):
    raw = b"first_name;last_name;active;experience\nMia;Schulz;yes;1\n"
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.file_errors == ["File looks semicolon-separated; save it as comma-separated CSV."]
    assert (result.rows, result.summary) == ([], EMPTY_SUMMARY)


@pytest.mark.parametrize(
    "raw, expected",
    [
        (b"\xff\xfe not utf8 \xff\xfe", "UTF-8"),
        (b"first_name,active\nMia,yes\n", "Missing columns: last_name"),
        (b"first_name,last_name,shoe_size\nMia,Schulz,42\n", "Unexpected columns: shoe_size"),
        (b"first_name,last_name,first_name\nMia,Schulz,Mia\n", "Duplicate column(s): first_name"),
    ],
)
def test_file_level_errors(tournament, raw, expected):
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.rows == []
    assert any(expected in e for e in result.file_errors)


def test_too_many_rows_is_file_error(tournament):
    rows = [f"A{i},B{i},,,,," for i in range(2001)]
    result = _parse(tournament, *rows)
    assert result.file_errors == ["Too many rows (2001). Max 2000 per import."]


def test_extra_cells_and_blank_rows(tournament):
    result = _parse(tournament, "Mia,Schulz,,,,,,oops", ",,,,,,", "Jon,Doe,,,,,")
    assert "extra cells" in result.rows[0].errors["__all__"]
    assert [(r.row_number, r.data["first_name"]) for r in result.rows] == [(2, "Mia"), (4, "Jon")]


def test_json_array_parsed_like_csv(tournament, league):
    team = TeamFactory(league=league, name="Robonauts")
    day = _day(tournament)
    payload = [
        {
            "first_name": "Mia",
            "last_name": "Schulz",
            "active": False,
            "experience": "2",
            "eligible_leagues": ["IR"],
            "available_windows": [f"{day} 09:00-12:00"],
            "cannot_host": ["Robonauts"],
        },
        {"first_name": "Jon", "last_name": "Doe"},
    ]
    result = parse_referee_file(io.BytesIO(json.dumps(payload).encode()), "refs.JSON", tournament)
    assert result.file_errors == []
    first, second = result.rows
    assert first.action == "create"
    assert first.data["active"] is False
    assert first.data["experience"] == "2.0"
    assert first.data["league_ids"] == [league.pk]
    assert first.data["conflict_team_ids"] == [team.pk]
    assert len(first.data["windows"]) == 1
    assert (second.row_number, second.data["active"], second.data["experience"]) == (3, True, None)


@pytest.mark.parametrize(
    "raw",
    [b'{"first_name": "Mia"}', b"[1, 2]", b"not json", b'"text"'],
)
def test_json_not_array_is_file_error(tournament, raw):
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert len(result.file_errors) == 1
    assert result.rows == []


def test_csv_with_nul_byte_is_file_error(tournament):
    result = _parse(tournament, "Mia\x00,Schulz,,,,,")
    assert result.rows == []
    assert "NUL" in result.file_errors[0]
    assert "Excel" in result.file_errors[0]


@pytest.mark.parametrize(
    "item",
    [
        {"first_name": "Mia\x00", "last_name": "S"},
        {"first_name": "Mia", "last_name": "S", "cannot_host": ["Robo\x00nauts"]},
    ],
)
def test_json_with_escaped_nul_is_file_error(tournament, item):
    raw = json.dumps([item]).encode()
    assert b"\\u0000" in raw
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.rows == []
    assert result.file_errors == [JSON_NUL_ERROR]
    assert "Excel" not in result.file_errors[0]


def test_json_with_raw_nul_byte_gets_the_json_message(tournament):
    raw = b'[{"first_name": "Mia\x00", "last_name": "S"}]'
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.file_errors == [JSON_NUL_ERROR]


@pytest.mark.parametrize("depth", [50, 5_000, 200_000])
def test_deeply_nested_json_is_file_error(tournament, depth):
    """Past the C parser's limit json.loads raises RecursionError; below it, a deep list
    would overflow ``_text``. Both are file errors, not a 500."""
    raw = '[{"first_name": "Mia", "last_name": "S", "cannot_host": ' + "[" * depth
    raw += "]" * depth + "}]"
    result = parse_referee_file(io.BytesIO(raw.encode()), "refs.json", tournament)
    assert result.rows == []
    assert len(result.file_errors) == 1


def test_json_object_value_is_file_error(tournament):
    raw = json.dumps([{"first_name": {"given": "Mia"}, "last_name": "S"}]).encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.rows == []
    assert "JSON values must be" in result.file_errors[0]


def test_json_unknown_key_is_file_error(tournament):
    raw = json.dumps([{"first_name": "Mia", "last_name": "S", "shoe": 1}]).encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.file_errors == ["Unexpected columns: shoe"]


def test_parser_writes_nothing(tournament, league):
    from soccer.models import Referee

    _parse(tournament, "Mia,Schulz,,,IR,,")
    assert Referee.objects.count() == 0


# --- assignment_problems -------------------------------------------------------------


@pytest.fixture
def assigned(tournament, league, stage):
    """Mia is assigned to scheduled IR#1:3 and is valid for it in every respect."""
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(
        stage=stage, code="IR#1:3", scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=match, referee=ref)  # adds eligibility and a covering window
    return ref, match


def _file_row(tournament, window="09:00-12:00", leagues="IR", active="yes", teams=""):
    day = _day(tournament)
    return _parse(tournament, f'Mia,Schulz,{active},,{leagues},"{day} {window}",{teams}').rows[0]


def test_assignment_problems_block_overwrite(tournament, assigned):
    row = _file_row(tournament, leagues="")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR"
    )


def test_assignment_ok_when_file_keeps_everything(tournament, assigned):
    row = _file_row(tournament)
    assert (row.action, row.errors) == ("update", {})


def test_assignment_problem_inactive(tournament, assigned):
    row = _file_row(tournament, active="no")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be active"
    )


def test_assignment_problem_window_not_covering(tournament, assigned):
    row = _file_row(tournament, window="13:00-17:00")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        f"Mia Schulz is assigned to IR#1:3 but would no longer be available "
        f"{_day(tournament)} 10:00-10:30"
    )


def test_assignment_problem_window_must_cover_whole_match(tournament, assigned):
    row = _file_row(tournament, window="09:00-10:20")
    assert "no longer be available" in row.errors["assignments"]


def test_new_team_conflict_lists_the_assignment_it_unassigns(tournament, league, assigned):
    _, match = assigned
    row = _file_row(tournament, teams=match.home_team.name)
    assert (row.action, row.errors) == ("update", {})
    assert row.data["unassign_match_ids"] == [match.pk]
    assert row.warnings["unassign"] == (
        f"from IR#1:3 (conflict with {match.home_team.name}) when imported"
    )


def test_team_conflict_leaves_played_matches_alone(tournament, league, assigned):
    _, match = assigned
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    row = _file_row(tournament, teams=match.home_team.name)
    assert "unassign_match_ids" not in row.data
    assert "unassign" not in row.warnings


def test_completed_match_is_not_reported(tournament, assigned):
    _, match = assigned
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    row = _file_row(tournament, leagues="", active="no")
    assert (row.action, row.errors) == ("update", {})


def test_assignment_problems_function_direct(tournament, league, assigned):
    from core.referees.csv_import import assignment_problems

    ref, match = assigned
    ok = {
        "active": True,
        "league_ids": [league.pk],
        "windows": [
            [
                (match.scheduled_start - datetime.timedelta(hours=1)).isoformat(),
                (match.scheduled_start + datetime.timedelta(hours=1)).isoformat(),
            ]
        ],
        "conflict_team_ids": [],
    }
    assert assignment_problems(ref, ok) == []
    bad = {**ok, "active": False, "league_ids": []}
    assert assignment_problems(ref, bad) == [
        "Mia Schulz is assigned to IR#1:3 but would no longer be active",
        "Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR",
    ]


def test_assignment_check_uses_template_duration_when_match_has_none(tournament, league, stage):
    from core.referees.csv_import import assignment_problems

    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(stage=stage, code="IR#1:4", scheduled_start=start, duration=None)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=start - datetime.timedelta(hours=1),
        ends_at=start + datetime.timedelta(hours=3),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    from soccer.models import MatchReferee

    MatchReferee.objects.create(match=match, referee=ref)
    duration = tournament.schedule_template.default_match_duration
    data = {
        "active": True,
        "league_ids": [league.pk],
        "windows": [
            [start.isoformat(), (start + duration - datetime.timedelta(minutes=1)).isoformat()]
        ],
        "conflict_team_ids": [],
    }
    assert len(assignment_problems(ref, data)) == 1
    data["windows"][0][1] = (start + duration).isoformat()
    assert assignment_problems(ref, data) == []


def test_normalize_name():
    assert normalize_name("  Jonas   WEBER ") == "jonas weber"
    assert normalize_name("Wéber") == "wéber"


def test_lookups_are_batched(tournament, league, django_assert_num_queries):
    for i in range(10):
        RefereeFactory(tournament=tournament, person__first_name=f"Ref{i}", person__last_name="Old")
    rows = [f"Ref{i},Old,,,IR,," for i in range(10)] + [f"New{i},Ref,,,IR,," for i in range(10)]
    # leagues, teams, referees, 3 existing-state tables, scheduled assignments
    with django_assert_num_queries(7):
        result = _parse(tournament, *rows)
    assert result.summary == {"create": 10, "update": 10, "unchanged": 0, "error": 0}


def test_cannot_host_accepts_comma_separated_names(tournament, league):
    robonauts = TeamFactory(league=league, name="Robonauts")
    twins = TeamFactory(league=league, name="Twins")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [robonauts.pk, twins.pk]


def test_cannot_host_whole_cell_is_tried_as_one_name_first(tournament, league):
    bots = TeamFactory(league=league, name="Bots, Inc")
    TeamFactory(league=league, name="Bots")
    TeamFactory(league=league, name="Inc")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk]


def test_cannot_host_mixes_semicolons_commas_and_comma_names(tournament, league):
    robonauts = TeamFactory(league=league, name="Robonauts")
    twins = TeamFactory(league=league, name="Twins")
    bots = TeamFactory(league=league, name="Bots, Inc")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc; Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk, robonauts.pk, twins.pk]


def test_cannot_host_unknown_part_of_comma_list_is_named(tournament, league):
    TeamFactory(league=league, name="Robonauts")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Nope"').rows
    assert row.errors["cannot_host"] == 'unknown team "Nope"'


# --- only problems the file introduces block ---------------------------------------


@pytest.fixture
def assigned_without_checks(tournament, league, stage):
    """Mia is assigned to IR#1:5 by the Assign button, which skips the availability and
    eligibility checks: she has no windows and no leagues, so the assignment is already
    "invalid" before any import."""
    from soccer.assignments import assign_referee

    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(
        stage=stage, code="IR#1:5", scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    assign_referee(match, ref)
    return ref, match


def test_preexisting_assignment_problems_do_not_block(tournament, assigned_without_checks):
    # Experience changes, so the row is an update and its assignments are re-checked.
    (row,) = _parse(
        tournament, "Mia,Schulz,,4", header="first_name,last_name,eligible_leagues,experience"
    ).rows
    assert (row.action, row.errors) == ("update", {})


def test_only_the_problem_the_file_introduces_blocks(tournament, league, assigned_without_checks):
    ref, _ = assigned_without_checks
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    # She still has no window (pre-existing); the file now also drops IR (new).
    (row,) = _parse(tournament, "Mia,Schulz,", header="first_name,last_name,eligible_leagues").rows
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:5 but would no longer be eligible for IR"
    )


# --- diff covers active / experience / name -------------------------------------------


def test_diff_shows_active_experience_and_name_casing(tournament):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        experience_level=Decimal("3"),
    )
    (row,) = _parse(
        tournament, "mia,SCHULZ,no,", header="first_name,last_name,active,experience"
    ).rows
    assert row.action == "update"
    assert row.diff == {
        "name": "Mia Schulz → mia SCHULZ",
        "active": "yes → no",
        "experience": "3.0 → (none)",
    }


def test_diff_experience_set_from_none(tournament):
    RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz", active=False
    )
    (row,) = _parse(
        tournament, "Mia,Schulz,yes,4", header="first_name,last_name,active,experience"
    ).rows
    assert row.diff == {"active": "no → yes", "experience": "(none) → 4.0"}


# --- QA fixes -------------------------------------------------------------------------


def test_leagues_may_be_separated_by_spaces(tournament, league, vis):
    (row,) = _parse(tournament, "Mia,Schulz,,,ir vis,,").rows
    assert row.errors == {}
    assert row.data["league_ids"] == [league.pk, vis.pk]
    (row,) = _parse(tournament, 'Mia,Schulz,,,"IR, VIS;IR",,').rows
    assert row.data["league_ids"] == [league.pk, vis.pk]


def test_header_only_file_is_a_file_error(tournament):
    result = _parse(tournament)
    assert result.file_errors == ["The file has no referee rows."]
    result = parse_referee_file(io.BytesIO(b"first_name,last_name\n\n,\n"), "r.csv", tournament)
    assert result.file_errors == ["The file has no referee rows."]


def test_existing_referee_without_changes_is_unchanged(tournament, league):
    ref = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        experience_level=2,
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    RefereeAvailabilityFactory(referee=ref)  # 09:00-12:00 on day one
    day = _day(tournament)
    result = _parse(tournament, f'Mia,Schulz,yes,2,IR,"{day} 09:00-12:00",', "Tim,Roth,yes,2,IR,,")
    mia, tim = result.rows
    assert (mia.action, mia.existing_pk, mia.diff) == ("unchanged", ref.pk, {})
    assert tim.action == "create"
    assert result.summary == {"create": 1, "update": 0, "unchanged": 1, "error": 0}


def test_moving_a_word_between_first_and_last_name_is_a_change(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Anna", person__last_name="van Berg")
    (row,) = _parse(tournament, "Anna van,Berg", header="first_name,last_name").rows
    assert row.action == "update"
    assert row.diff == {"name": "Anna / van Berg → Anna van / Berg"}


def test_moving_a_word_out_of_an_empty_last_name_is_shown_as_a_move(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Anna Berg", person__last_name="")
    (row,) = _parse(tournament, "Anna,Berg", header="first_name,last_name").rows
    assert row.action == "update"
    assert row.diff == {"name": "Anna Berg /  → Anna / Berg"}


# --- more file shapes, names and windows ------------------------------------------------


def _berlin(tournament, start, end):
    """The demo tournament's zone and dates: no clock change inside them."""
    tournament.timezone = "Europe/Berlin"
    tournament.start_date, tournament.end_date = start, end
    tournament.save()
    return zoneinfo.ZoneInfo("Europe/Berlin")


def test_columns_may_come_in_any_order(tournament, league):
    team = TeamFactory(league=league, name="Robonauts")
    day = _day(tournament)
    (row,) = _parse(
        tournament,
        f'Robonauts,"{day} 09:00-12:00",IR,3,no,Schulz,Mia',
        header=",".join(reversed(HEADER.split(","))),
    ).rows
    assert (row.action, row.errors) == ("create", {})
    assert (row.data["first_name"], row.data["last_name"]) == ("Mia", "Schulz")
    assert (row.data["active"], row.data["experience"]) == (False, "3.0")
    assert row.data["league_ids"] == [league.pk]
    assert row.data["conflict_team_ids"] == [team.pk]
    assert len(row.data["windows"]) == 1


@pytest.mark.parametrize("column", ["email", "notes", "priority", "level"])
def test_columns_the_format_does_not_have_are_refused(tournament, column):
    raw = f"first_name,last_name,{column}\nMia,Schulz,x\n".encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.file_errors == [f"Unexpected columns: {column}"]
    assert result.rows == []


def test_spaces_inside_names_collapse_to_one(tournament):
    (row,) = _parse(tournament, "  Peter ,  van   der Berg ", header="first_name,last_name").rows
    assert (row.data["first_name"], row.data["last_name"]) == ("Peter", "van der Berg")


def test_umlauts_and_accents_survive_as_written(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Jürgen", person__last_name="Müller")
    result = _parse(
        tournament,
        "JÜRGEN,müller",
        "Zoë,Lefèvre",
        "Łukasz,Wiśniewski",
        header="first_name,last_name",
    )
    assert [r.action for r in result.rows] == ["update", "create", "create"]
    assert [(r.data["first_name"], r.data["last_name"]) for r in result.rows[1:]] == [
        ("Zoë", "Lefèvre"),
        ("Łukasz", "Wiśniewski"),
    ]


def test_decomposed_umlauts_match_the_existing_referee(tournament):
    import unicodedata

    jurgen = RefereeFactory(
        tournament=tournament, person__first_name="Jürgen", person__last_name="Müller"
    )
    decomposed = unicodedata.normalize("NFD", "Jürgen,Müller")
    assert decomposed != "Jürgen,Müller"
    (row,) = _parse(tournament, decomposed, header="first_name,last_name").rows
    assert (row.action, row.existing_pk) == ("unchanged", jurgen.pk)
    assert (row.data["first_name"], row.data["last_name"]) == ("Jürgen", "Müller")


def test_decomposed_team_name_matches(tournament, league):
    import unicodedata

    team = TeamFactory(league=league, name="Kölner Kicker")
    cell = unicodedata.normalize("NFD", "Kölner Kicker")
    (row,) = _parse(
        tournament, f"Mia,Schulz,{cell}", header="first_name,last_name,cannot_host"
    ).rows
    assert row.data["conflict_team_ids"] == [team.pk]


@pytest.mark.parametrize(
    "cell, expected",
    [
        ("-3", None),
        ("5.1", None),
        ("2.55", None),
        ("abc", None),
        ("nan", None),
        ("0", "0.0"),
        ("5", "5.0"),
        ("2,5", "2.5"),
        ("2.5", "2.5"),
        ("03", "3.0"),
    ],
)
def test_experience_bounds(tournament, cell, expected):
    (row,) = _parse(
        tournament, f'Mia,Schulz,"{cell}"', header="first_name,last_name,experience"
    ).rows
    if expected is None:
        assert "from 0 to 5" in row.errors["experience"]
    else:
        assert (row.errors, row.data["experience"]) == ({}, expected)


@pytest.mark.parametrize(
    "cell, expected",
    [("0", 0), ("12", 12), ("32767", 32767), ("-1", None), ("2.5", None), ("32768", None)],
)
def test_past_events_bounds(tournament, cell, expected):
    (row,) = _parse(
        tournament, f"Mia,Schulz,{cell}", header="first_name,last_name,past_events"
    ).rows
    if expected is None:
        assert "whole number" in row.errors["past_events"]
    else:
        assert (row.errors, row.data["past_events"]) == ({}, expected)


def test_position_column_is_accepted_ignored_and_warned_about(tournament):
    result = _parse(tournament, "Mia,Schulz,3", header="first_name,last_name,position")
    assert result.file_errors == []
    (row,) = result.rows
    assert (row.action, row.errors) == ("create", {})
    assert "position" not in row.data
    assert "position" not in result.columns
    assert result.file_warnings == [LEGACY_POSITION_WARNING]


def test_position_cell_never_changes_an_existing_referee(tournament):
    RefereeFactory(tournament=tournament, person__first_name="Mia", person__last_name="Schulz")
    (row,) = _parse(tournament, "Mia,Schulz,9", header="first_name,last_name,position").rows
    assert (row.action, row.diff) == ("unchanged", {})


def test_no_warning_without_the_position_column(tournament):
    assert _parse(tournament, "Mia,Schulz", header="first_name,last_name").file_warnings == []


def test_diff_shows_past_events_change(tournament):
    RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz", past_events=2
    )
    (row,) = _parse(tournament, "Mia,Schulz,5", header="first_name,last_name,past_events").rows
    assert row.diff == {"past_events": "2 → 5"}


def test_windows_are_read_in_the_tournament_time_zone(tournament):
    tz = _berlin(tournament, datetime.date(2027, 3, 3), datetime.date(2027, 3, 7))
    (row,) = _parse(
        tournament,
        'Mia,Schulz,"2027-03-03 09:00-17:00"',
        header="first_name,last_name,available_windows",
    ).rows
    [[start, end]] = row.data["windows"]
    assert start == "2027-03-03T09:00:00+01:00"
    assert end == "2027-03-03T17:00:00+01:00"
    assert datetime.datetime.fromisoformat(start).astimezone(tz).hour == 9


def test_windows_on_both_sides_of_a_clock_change(tournament):
    """Berlin springs forward on 2027-03-28: +01:00 before, +02:00 after."""
    _berlin(tournament, datetime.date(2027, 3, 27), datetime.date(2027, 3, 29))
    (row,) = _parse(
        tournament,
        'Mia,Schulz,"2027-03-27 09:00-10:00; 2027-03-29 09:00-10:00; 2027-03-27 22:00 - 2027-03-28 06:00"',
        header="first_name,last_name,available_windows",
    ).rows
    starts = [datetime.datetime.fromisoformat(s) for s, _ in row.data["windows"]]
    assert [s.astimezone(datetime.UTC).hour for s in starts] == [8, 7, 21]
    overnight_start, overnight_end = (
        datetime.datetime.fromisoformat(v) for v in row.data["windows"][2]
    )
    assert overnight_end - overnight_start == datetime.timedelta(hours=7)


def test_ambiguous_fall_back_time_reads_as_its_first_occurrence():
    tz = zoneinfo.ZoneInfo("Europe/Berlin")  # 2027-10-31 03:00 CEST goes back to 02:00 CET
    ((start, _end),) = parse_windows("2027-10-31 02:30-04:00", tz)
    assert start.astimezone(datetime.UTC) == datetime.datetime(
        2027, 10, 31, 0, 30, tzinfo=datetime.UTC
    )


@pytest.mark.parametrize(
    "cell, ok",
    [
        ("2027-03-02 18:00 - 2027-03-03 10:00", True),  # starts the evening before
        ("2027-03-07 22:00 - 2027-03-08 06:00", True),  # ends the morning after
        ("2027-03-01 00:00 - 2027-03-09 00:00", True),  # wider than the whole tournament
        ("2027-03-02 20:00 - 2027-03-03 00:00", False),  # ends exactly when it starts
        ("2027-03-08 00:00-02:00", False),  # starts exactly when it is over
        ("2027-03-01 09:00-17:00", False),
        ("2027-03-09 09:00-17:00", False),
    ],
)
def test_window_must_overlap_the_tournament_in_local_time(tournament, cell, ok):
    _berlin(tournament, datetime.date(2027, 3, 3), datetime.date(2027, 3, 7))
    (row,) = _parse(
        tournament, f'Mia,Schulz,"{cell}"', header="first_name,last_name,available_windows"
    ).rows
    if ok:
        assert row.errors == {}
    else:
        assert "fully outside the tournament" in row.errors["available_windows"]


def test_overlapping_windows_are_kept_and_repeats_dropped(tournament):
    day = _day(tournament)
    (row,) = _parse(
        tournament,
        f'Mia,Schulz,"{day} 09:00-13:00; {day} 12:00-16:00; {day} 9:00 - 13:00"',
        header="first_name,last_name,available_windows",
    ).rows
    assert row.errors == {}
    tz = _tz(tournament)
    assert [
        tuple(datetime.datetime.fromisoformat(v).astimezone(tz).strftime("%H:%M") for v in pair)
        for pair in row.data["windows"]
    ] == [("09:00", "13:00"), ("12:00", "16:00")]


@pytest.mark.parametrize(
    "cell", ["03.03.2027 09:00-17:00", "{day}T09:00-12:00", "{day} 22:00-24:30"]
)
def test_window_spellings_that_are_refused(tournament, cell):
    cell = cell.format(day=_day(tournament))
    (row,) = _parse(
        tournament, f'Mia,Schulz,"{cell}"', header="first_name,last_name,available_windows"
    ).rows
    assert "Expected" in row.errors["available_windows"]


def test_every_unknown_league_is_named(tournament, league):
    (row,) = _parse(
        tournament, 'Mia,Schulz,"IR, OPEN, rcj-soc"', header="first_name,last_name,eligible_leagues"
    ).rows
    message = row.errors["eligible_leagues"]
    assert 'unknown league "OPEN"' in message
    assert 'unknown league "rcj-soc"' in message
    assert "league_ids" not in row.data


def test_existing_referee_named_twice_in_the_file_is_not_overwritten(tournament):
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Test", person__last_name="Ref 2"
    )
    result = _parse(
        tournament, "Test,Ref 2,1", "TEST,ref 2,2", header="first_name,last_name,experience"
    )
    assert [r.action for r in result.rows] == ["error", "error"]
    assert all(r.errors["name"].startswith("Duplicate of row") for r in result.rows)
    assert all(r.existing_pk == ref.pk for r in result.rows)


@pytest.mark.parametrize(
    "cell, hint",
    [
        ("2027-03-07 22:00-24:00", "2027-03-07 22:00 - 2027-03-08 00:00"),
        ("2027-03-07 22:00 - 2027-03-07 24:00", "2027-03-07 22:00 - 2027-03-08 00:00"),
        ("2027-03-06 24:00-02:00", "2027-03-07 00:00 - 2027-03-07 02:00"),
        ("2027-02-28 20:00-24:00", "2027-02-28 20:00 - 2027-03-01 00:00"),
    ],
)
def test_24_00_names_the_overnight_spelling(cell, hint):
    tz = zoneinfo.ZoneInfo("Europe/Berlin")
    with pytest.raises(ValueError) as excinfo:
        parse_windows(cell, tz)
    assert str(excinfo.value) == (
        f'Window "{cell}" uses 24:00. Write midnight as 00:00 of the next day: "{hint}".'
    )
    assert parse_windows(hint, tz)  # the suggestion itself is accepted


def test_24_00_on_an_impossible_date_gets_the_generic_message():
    with pytest.raises(ValueError, match="Cannot read window"):
        parse_windows("2027-02-30 22:00-24:00", zoneinfo.ZoneInfo("Europe/Berlin"))


def _windows_row(tournament, cell):
    _berlin(tournament, datetime.date(2027, 3, 3), datetime.date(2027, 3, 7))
    (row,) = _parse(
        tournament, f'Mia,Schulz,"{cell}"', header="first_name,last_name,available_windows"
    ).rows
    return row


def test_overlapping_windows_warn_but_do_not_block(tournament):
    row = _windows_row(tournament, "2027-03-04 09:00-13:00; 2027-03-04 12:00-16:00")
    assert (row.action, row.errors) == ("create", {})
    assert row.warnings == {
        "available_windows": (
            "Mia Schulz: 2027-03-04 09:00-13:00 and 2027-03-04 12:00-16:00 overlap; "
            'write "2027-03-04 09:00-16:00" if that is one stretch of time. They are kept as '
            "separate windows, and automatic scheduling only assigns a match that fits inside one window."
        )
    }
    assert len(row.data["windows"]) == 2  # stored as written, not merged


def test_windows_that_only_meet_warn_too(tournament):
    row = _windows_row(tournament, "2027-03-05 09:00-12:00; 2027-03-05 12:00-14:00")
    warning = row.warnings["available_windows"]
    assert "2027-03-05 09:00-12:00 and 2027-03-05 12:00-14:00 meet" in warning
    assert '"2027-03-05 09:00-14:00"' in warning


def test_each_clashing_group_is_named_and_separate_windows_are_quiet(tournament):
    row = _windows_row(
        tournament,
        "2027-03-04 12:00-16:00; 2027-03-04 09:00-13:00; 2027-03-04 15:00-17:00; "
        "2027-03-05 09:00-10:00; 2027-03-06 08:00-09:00; 2027-03-06 08:30-08:45",
    )
    warning = row.warnings["available_windows"]
    assert (
        "2027-03-04 09:00-13:00 and 2027-03-04 12:00-16:00 and 2027-03-04 15:00-17:00 overlap; "
        'write "2027-03-04 09:00-17:00"'
    ) in warning
    assert 'write "2027-03-06 08:00-09:00"' in warning
    assert "2027-03-05" not in warning
    assert _windows_row(tournament, "2027-03-04 09:00-12:00; 2027-03-04 13:00-16:00").warnings == {}


def test_no_window_warning_without_the_column(tournament):
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    for hours in ((9, 13), (12, 16)):
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=datetime.datetime.combine(
                tournament.start_date, datetime.time(hours[0]), tzinfo=_tz(tournament)
            ),
            ends_at=datetime.datetime.combine(
                tournament.start_date, datetime.time(hours[1]), tzinfo=_tz(tournament)
            ),
        )
    (row,) = _parse(tournament, "Mia,Schulz,3", header="first_name,last_name,experience").rows
    assert row.warnings == {}


# --- organizations and regions (#382) ----------------------------------------------------------


def test_organizations_cell_is_split_cleaned_and_deduplicated(tournament):
    (row,) = _parse(
        tournament,
        'Mia,Schulz,"Gymnasium  Nord; robo club;gymnasium nord;"',
        header="first_name,last_name,organizations",
    ).rows
    assert (row.errors, row.data["organizations"]) == ({}, ["Gymnasium Nord", "robo club"])
    json.dumps(row.data)


def test_too_many_or_too_long_organizations_are_row_errors(tournament):
    many = "; ".join(f"School {i}" for i in range(11))
    long = "x" * 121
    result = _parse(
        tournament,
        f"A,One,{many}",
        f"B,Two,{long}",
        header="first_name,last_name,organizations",
    )
    assert all("organizations" in row.errors for row in result.rows)


@pytest.mark.parametrize(
    "cell, expected",
    [
        ("Germany", ["germany"]),
        ("new-zealand", ["new-zealand"]),
        ("USA", ["usa"]),
        ("Austria; Germany", ["austria", "germany"]),  # the first is home
        ("Germany; germany; Austria", ["germany", "austria"]),
        ("", []),
    ],
)
def test_regions_are_read_by_name_or_code_in_order(tournament, cell, expected):
    header = "first_name,last_name,regions"
    (row,) = _parse(tournament, f'Mia,Schulz,"{cell}"', header=header).rows
    assert (row.errors, row.data["regions"]) == ({}, expected)


def test_old_region_header_is_read_as_regions(tournament):
    (row,) = _parse(
        tournament, 'Mia,Schulz,"Austria; Germany"', header="first_name,last_name,region"
    ).rows
    assert (row.errors, row.data["regions"]) == ({}, ["austria", "germany"])


@pytest.mark.parametrize("cell", ["Atlantis", "Germany; Atlantis"])
def test_unknown_region_is_a_row_error(tournament, cell):
    header = "first_name,last_name,regions"
    (row,) = _parse(tournament, f'Mia,Schulz,"{cell}"', header=header).rows
    assert row.action == "error"
    assert "Not an RCJ region" in row.errors["regions"]


def test_more_than_five_regions_is_a_row_error(tournament):
    cell = "; ".join(["germany", "austria", "japan", "usa", "india", "france"])
    (row,) = _parse(tournament, f'Mia,Schulz,"{cell}"', header="first_name,last_name,regions").rows
    assert row.action == "error"
    assert "At most 5" in row.errors["regions"]


def test_diff_shows_organization_and_region_changes(tournament):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=["A"],
        regions=["germany"],
    )
    (row,) = _parse(
        tournament,
        'Mia,Schulz,"A; B","Japan; Germany"',
        header="first_name,last_name,organizations,regions",
    ).rows
    assert row.diff == {"organizations": "A → A; B", "regions": "Germany → Japan; Germany"}


def test_an_identical_organization_list_is_unchanged(
    tournament,
):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=["A"],
    )
    (row,) = _parse(tournament, "Mia,Schulz,A", header="first_name,last_name,organizations").rows
    assert (row.action, row.diff) == ("unchanged", {})


def test_notify_consent_column_reads_yes_no_and_flags_junk(tournament):
    header = "first_name,last_name,notify_consent"
    rows = _parse(
        tournament, "Mia,Schulz,yes", "Tim,Roth,no", "Eva,Berg,", "Joe,Doe,maybe", header=header
    ).rows
    assert [row.data.get("notify_consent") for row in rows[:3]] == [False, False, False]
    # A new referee has no login email yet, so a "yes" is dropped with a warning.
    assert "notify_consent" in rows[0].warnings
    assert "notify_consent" in rows[3].errors
