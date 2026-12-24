import datetime
import io
import json
import zoneinfo
from decimal import Decimal

import pytest

from core.calendar.hours import day_label
from core.referees.csv_import import (
    parse_referee_file,
    parse_windows,
)
from core.teams.csv_import import JSON_NUL_ERROR
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.referee_import_parser_helpers import HEADER, _day, _parse, _tz
from core.tests.referee_import_parser_helpers import vis as vis
from soccer.tests.factories import (
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)

pytestmark = pytest.mark.django_db


EMPTY_SUMMARY = {"create": 0, "update": 0, "error": 0}


def test_a_valid_row_creates_and_its_cells_are_read(tournament, league, vis):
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

    # Blank cells: active, no experience, nothing else.
    (row,) = _parse(tournament, "Mia,Schulz,,,,,").rows
    assert row.data["active"] is True
    assert row.data["experience"] is None
    assert row.data["league_ids"] == row.data["windows"] == row.data["conflict_team_ids"] == []
    for cell, expected in (("yes", True), ("TRUE", True), ("no", False), ("0", False)):
        (row,) = _parse(tournament, f"Mia,Schulz,{cell},,,,").rows
        assert row.data["active"] is expected, cell
    result = _parse(tournament, "Mia,Schulz,maybe,,,,", "Jon,Doe,,5.1,,,", "Eve,Roe,,x,,,")
    assert "yes/no" in result.rows[0].errors["active"]
    assert "from 0 to 5" in result.rows[1].errors["experience"]
    assert "from 0 to 5" in result.rows[2].errors["experience"]
    result = _parse(tournament, ",Ok,,,,,", "Mia,,,,,,", f"{'x' * 101},Ok,,,,,")
    assert result.rows[0].errors == {"first_name": "Required."}
    assert result.rows[1].errors == {"last_name": "Required."}
    assert "Too long" in result.rows[2].errors["first_name"]

    # A BOM and spaces around cells are tolerated; only the names are required.
    raw = ("\ufeff" + HEADER.replace(",", " , ") + "\n" + "  Mia , Schulz ,yes, 3 ,,,\n").encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.file_errors == []
    (row,) = result.rows
    assert (row.data["first_name"], row.data["last_name"], row.data["experience"]) == (
        "Mia",
        "Schulz",
        "3.0",
    )
    result = parse_referee_file(
        io.BytesIO(b"first_name,last_name\nMia,Schulz\n"), "refs.csv", tournament
    )
    (row,) = result.rows
    assert (row.action, row.errors) == ("create", {})
    # Extra cells are an error, blank rows are skipped.
    result = _parse(tournament, "Mia,Schulz,,,,,,oops", ",,,,,,", "Jon,Doe,,,,,")
    assert "extra cells" in result.rows[0].errors["__all__"]
    assert [(r.row_number, r.data["first_name"]) for r in result.rows] == [(2, "Mia"), (4, "Jon")]

    # The parser reads; it writes nothing.
    from soccer.models import Referee

    assert Referee.objects.count() == 0


def test_a_row_finds_its_referee_by_normalized_name(tournament):
    jonas = RefereeFactory(
        tournament=tournament, person__first_name="Jonas", person__last_name="Weber"
    )
    RefereeFactory(tournament=tournament, person__first_name="Jonas", person__last_name="Wéber")
    result = _parse(tournament, "jonas,  weber,,,,,", "Jonas,Weber2,,,,,")
    first, second = result.rows
    assert (first.action, first.existing_pk) == ("update", jonas.pk)  # case and spaces
    assert (second.action, second.existing_pk) == ("create", None)
    assert result.summary == {"create": 1, "update": 1, "unchanged": 0, "error": 0}

    RefereeFactory(tournament=tournament, person__first_name="Hans", person__last_name="Weber")
    (row,) = _parse(tournament, "Hans,Wéber,,,,,").rows
    assert (row.action, row.existing_pk) == ("create", None)  # an accent is another person

    RefereeFactory(person__first_name="Pia", person__last_name="Foreign")  # another tournament
    (row,) = _parse(tournament, "Pia,Foreign,,,,,").rows
    assert row.action == "create"

    RefereeFactory(tournament=tournament, person__first_name="Ola", person__last_name="Twin")
    RefereeFactory(tournament=tournament, person__first_name="ola", person__last_name="twin")
    (row,) = _parse(tournament, "Ola,Twin,,,,,").rows
    assert row.action == "error"
    assert "2 referees" in row.errors["name"]

    result = _parse(tournament, "Mia,Schulz,,,,,", "mia,  schulz,,,,,", "Other,Person,,,,,")
    assert [r.action for r in result.rows] == ["error", "error", "create"]
    assert result.rows[0].errors["name"] == "Duplicate of row(s) 3 in this file."
    assert result.summary == {"create": 1, "update": 0, "unchanged": 0, "error": 2}


def test_league_and_team_cells_are_matched_or_named_in_the_error(tournament, league, vis):
    (row,) = _parse(tournament, "Mia,Schulz,,,IR; XYZ,,").rows
    assert row.action == "error"
    assert row.errors["eligible_leagues"] == 'unknown league "XYZ". This tournament has IR, VIS'
    (row,) = _parse(tournament, "Mia,Schulz,,,ir; IR,,").rows
    assert row.data["league_ids"] == [league.pk]  # case-insensitive, deduplicated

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
    alpha = TeamFactory(league=league, name="Team  Alpha")
    (row,) = _parse(tournament, "Mia,Schulz,,,,,team alpha").rows
    assert row.data["conflict_team_ids"] == [alpha.pk]  # case and spacing are ignored


@pytest.mark.sweep
def test_the_row_of_an_existing_referee_says_what_it_changes(tournament, league, vis):
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    PersonAvailabilityFactory(referee=ref)  # 09:00-12:00 on day one
    old_team = TeamFactory(league=league, name="Robonauts")
    TeamFactory(league=vis, name="Zed")
    RefereeTeamConflictFactory(referee=ref, team=old_team)
    day = _day(tournament)
    shown, zone = (
        day_label(tournament.start_date),
        ref.person.availability.get().starts_at.astimezone(_tz(tournament)).tzname(),
    )
    (row,) = _parse(tournament, f'Mia,Schulz,,,VIS,"{day} 09:00-12:00; {day} 13:00-17:00",Zed').rows
    assert row.action == "update"
    assert row.diff == {
        "eligible_leagues": "IR → VIS",
        "available_windows": f"{shown} 09:00-12:00 {zone} → "
        f"{shown} 09:00-12:00 {zone}, {shown} 13:00-17:00 {zone}",
        "cannot_host": "Robonauts (IR) → Zed (VIS)",
    }

    ref2 = RefereeFactory(tournament=tournament, person__first_name="Jon", person__last_name="Doe")
    RefereeLeagueEligibilityFactory(referee=ref2, league=league)
    (row,) = _parse(tournament, "Jon,Doe,,,IR,,").rows
    assert row.diff == {}
    (row,) = _parse(tournament, "Jon,Doe,,,,,").rows
    assert row.diff == {"eligible_leagues": "IR → (none)"}

    # Columns the file lacks leave the existing values alone.
    other = RefereeFactory(
        tournament=tournament,
        person__first_name="Ann",
        person__last_name="Poe",
        active=False,
        experience_level=Decimal("4"),
    )
    RefereeLeagueEligibilityFactory(referee=other, league=league)
    avail = PersonAvailabilityFactory(referee=other)
    conflict = RefereeTeamConflictFactory(referee=other, team=TeamFactory(league=league))
    result = parse_referee_file(io.BytesIO(b"first_name,last_name\nAnn,Poe\n"), "r.csv", tournament)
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


@pytest.mark.sweep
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
    last, after = _day(tournament, 2), _day(tournament, 3)  # an overnight window on the last day
    (row,) = _parse(tournament, f'Mia,Schulz,,,,"{last} 22:00 - {after} 06:00",').rows
    assert row.errors == {}

    tournament.timezone = "Europe/Bratislava"
    tournament.start_date = datetime.date(2026, 3, 28)
    tournament.end_date = datetime.date(2026, 3, 30)
    (row,) = _parse(tournament, 'Mia,Schulz,,,,"2026-03-29 02:30-04:00",').rows
    assert row.action == "error"
    assert "doesn't exist in Europe/Bratislava" in row.errors["available_windows"]


def test_a_csv_file_is_refused_whole_when_its_shape_is_wrong(tournament):
    raw = b"first_name;last_name;active;experience\nMia;Schulz;yes;1\n"
    result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
    assert result.file_errors == ["File looks semicolon-separated; save it as comma-separated CSV."]
    assert (result.rows, result.summary) == ([], EMPTY_SUMMARY)
    for raw, expected in (
        (b"\xff\xfe not utf8 \xff\xfe", "UTF-8"),
        (b"first_name,active\nMia,yes\n", "Missing columns: last_name"),
        (b"first_name,last_name,shoe_size\nMia,Schulz,42\n", "Unexpected columns: shoe_size"),
        (b"first_name,last_name,first_name\nMia,Schulz,Mia\n", "Duplicate column(s): first_name"),
    ):
        result = parse_referee_file(io.BytesIO(raw), "refs.csv", tournament)
        assert result.rows == [], expected
        assert any(expected in e for e in result.file_errors), expected
    result = _parse(tournament, *[f"A{i},B{i},,,,," for i in range(2001)])
    assert result.file_errors == ["Too many rows (2001). Max 2000 per import."]
    result = _parse(tournament, "Mia\x00,Schulz,,,,,")
    assert result.rows == []
    assert "NUL" in result.file_errors[0]
    assert "Excel" in result.file_errors[0]


def test_a_json_file_is_read_like_a_csv_or_refused_whole(tournament, league):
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

    for raw in (b'{"first_name": "Mia"}', b"[1, 2]", b"not json", b'"text"'):
        result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
        assert len(result.file_errors) == 1, raw
        assert result.rows == []
    for item in (
        {"first_name": "Mia\x00", "last_name": "S"},
        {"first_name": "Mia", "last_name": "S", "cannot_host": ["Robo\x00nauts"]},
    ):
        raw = json.dumps([item]).encode()
        assert b"\\u0000" in raw
        result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
        assert result.rows == []
        assert result.file_errors == [JSON_NUL_ERROR]
        assert "Excel" not in result.file_errors[0]
    raw = b'[{"first_name": "Mia\x00", "last_name": "S"}]'
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.file_errors == [JSON_NUL_ERROR]
    # Past the C parser's limit json.loads raises RecursionError; below it, a deep list would
    # overflow ``_text``. Both are file errors, not a 500.
    for depth in (50, 5_000, 200_000):
        raw = '[{"first_name": "Mia", "last_name": "S", "cannot_host": ' + "[" * depth
        raw += "]" * depth + "}]"
        result = parse_referee_file(io.BytesIO(raw.encode()), "refs.json", tournament)
        assert result.rows == [] and len(result.file_errors) == 1, depth
    raw = json.dumps([{"first_name": {"given": "Mia"}, "last_name": "S"}]).encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.rows == []
    assert "JSON values must be" in result.file_errors[0]
    raw = json.dumps([{"first_name": "Mia", "last_name": "S", "shoe": 1}]).encode()
    result = parse_referee_file(io.BytesIO(raw), "refs.json", tournament)
    assert result.file_errors == ["Unexpected columns: shoe"]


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


@pytest.mark.sweep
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
