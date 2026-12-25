"""Referee import parser: diffs, file shapes, names, windows, organizations and regions."""

import datetime
import io
import json
import unicodedata
import zoneinfo
from decimal import Decimal

import pytest

from core.affiliation import split_organizations
from core.tests.factories import TeamFactory
from core.tests.referee_import_parser_helpers import HEADER, _day, _parse, _tz
from core.tests.referee_import_parser_helpers import vis as vis
from soccer.referees.csv_import import (
    LEGACY_POSITION_WARNING,
    parse_referee_file,
)
from soccer.referees.windows import parse_windows
from soccer.tests.factories import (
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.helpers import file_errors

pytestmark = pytest.mark.django_db


def _berlin(tournament, start, end):
    """The demo tournament's zone and dates: no clock change inside them."""
    tournament.timezone = "Europe/Berlin"
    tournament.start_date, tournament.end_date = start, end
    tournament.save()
    return zoneinfo.ZoneInfo("Europe/Berlin")


def _one(tournament, line, header):
    (row,) = _parse(tournament, line, header=header).rows
    return row


def test_the_diff_of_an_update_says_what_changes(tournament, league):
    """Each referee is its own row of the file; the diff names only what changes."""
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        experience_level=Decimal("3"),
    )
    row = _one(tournament, "mia,SCHULZ,no,", "first_name,last_name,active,experience")
    assert row.action == "update"
    assert row.diff == {
        "name": "Mia Schulz → mia SCHULZ",
        "active": "yes → no",
        "experience": "3.0 → (none)",
    }

    RefereeFactory(
        tournament=tournament, person__first_name="Nia", person__last_name="Roth", active=False
    )
    row = _one(tournament, "Nia,Roth,yes,4", "first_name,last_name,active,experience")
    assert row.diff == {"active": "no → yes", "experience": "(none) → 4.0"}

    ref = RefereeFactory(
        tournament=tournament,
        person__first_name="Eve",
        person__last_name="Lang",
        experience_level=2,
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    PersonAvailabilityFactory(referee=ref)  # 09:00-12:00 on day one
    day = _day(tournament)
    result = _parse(tournament, f'Eve,Lang,yes,2,IR,"{day} 09:00-12:00",', "Tim,Roth,yes,2,IR,,")
    eve, tim = result.rows
    assert (eve.action, eve.existing_pk, eve.diff) == ("unchanged", ref.pk, {})
    assert tim.action == "create"
    assert result.summary == {"create": 1, "update": 0, "unchanged": 1, "error": 0}

    # Moving a word between the first and the last name is a change, and shown as a move.
    RefereeFactory(tournament=tournament, person__first_name="Anna", person__last_name="van Berg")
    row = _one(tournament, "Anna van,Berg", "first_name,last_name")
    assert row.action == "update"
    assert row.diff == {"name": "Anna / van Berg → Anna van / Berg"}
    RefereeFactory(tournament=tournament, person__first_name="Ida Berg", person__last_name="")
    row = _one(tournament, "Ida,Berg", "first_name,last_name")
    assert row.action == "update"
    assert row.diff == {"name": "Ida Berg /  → Ida / Berg"}

    RefereeFactory(
        tournament=tournament, person__first_name="Pat", person__last_name="Events", past_events=2
    )
    row = _one(tournament, "Pat,Events,5", "first_name,last_name,past_events")
    assert row.diff == {"past_events": "2 → 5"}

    RefereeFactory(
        tournament=tournament,
        person__first_name="Orla",
        person__last_name="Orgs",
        organizations=["A"],
        regions=["germany"],
    )
    row = _one(
        tournament,
        'Orla,Orgs,"A; B","Japan; Germany"',
        "first_name,last_name,organizations,regions",
    )
    assert row.diff == {"organizations": "A → A; B", "regions": "Germany → Japan; Germany"}
    row = _one(tournament, "Orla,Orgs,A", "first_name,last_name,organizations")
    assert (row.action, row.diff) == ("unchanged", {})  # an identical organization list

    # The legacy position column is accepted, ignored and warned about; its cell never changes
    # an existing referee.
    result = _parse(tournament, "Quin,Schulz,3", header="first_name,last_name,position")
    (row,) = result.rows
    assert (row.action, row.errors) == ("create", {})
    assert "position" not in row.data and "position" not in result.columns
    assert result.file_warnings == [LEGACY_POSITION_WARNING]
    row = _one(tournament, "Orla,Orgs,9", "first_name,last_name,position")
    assert (row.action, row.diff) == ("unchanged", {})
    assert _parse(tournament, "Mia,Schulz", header="first_name,last_name").file_warnings == []

    # Windows stored as two overlapping ones raise no warning when the file has no such column.
    for hours in ((9, 13), (12, 16)):
        PersonAvailabilityFactory(
            referee=ref,
            starts_at=datetime.datetime.combine(
                tournament.start_date, datetime.time(hours[0]), tzinfo=_tz(tournament)
            ),
            ends_at=datetime.datetime.combine(
                tournament.start_date, datetime.time(hours[1]), tzinfo=_tz(tournament)
            ),
        )
    assert _one(tournament, "Eve,Lang,3", "first_name,last_name,experience").warnings == {}


def test_names_headers_and_unicode_shapes(tournament, league, vis):
    # Leagues may be separated by spaces, commas and semicolons.
    (row,) = _parse(tournament, "Mia,Schulz,,,ir vis,,").rows
    assert row.errors == {}
    assert row.data["league_ids"] == [league.pk, vis.pk]
    (row,) = _parse(tournament, 'Mia,Schulz,,,"IR, VIS;IR",,').rows
    assert row.data["league_ids"] == [league.pk, vis.pk]
    # Every unknown league is named.
    row = _one(
        tournament, 'Mia,Schulz,"IR, OPEN, rcj-soc"', "first_name,last_name,eligible_leagues"
    )
    message = row.errors["eligible_leagues"]
    assert 'unknown league "OPEN"' in message and 'unknown league "rcj-soc"' in message
    assert "league_ids" not in row.data

    # Columns may come in any order.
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
    # Columns the format does not have are refused.
    for column in ("email", "priority"):
        raw = f"first_name,last_name,{column}\nMia,Schulz,x\n".encode()
        errors = file_errors(parse_referee_file, io.BytesIO(raw), "refs.csv", tournament)
        assert errors == [f"Unexpected columns: {column}"], column
    # A header-only file has no rows.
    assert file_errors(_parse, tournament) == ["The file has no referee rows."]
    blank = io.BytesIO(b"first_name,last_name\n\n,\n")
    assert file_errors(parse_referee_file, blank, "r.csv", tournament) == [
        "The file has no referee rows."
    ]

    # Names: spaces collapse, umlauts and accents survive as written, decomposed ones match.
    row = _one(tournament, "  Peter ,  van   der Berg ", "first_name,last_name")
    assert (row.data["first_name"], row.data["last_name"]) == ("Peter", "van der Berg")
    jurgen = RefereeFactory(
        tournament=tournament, person__first_name="Jürgen", person__last_name="Müller"
    )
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
    decomposed = unicodedata.normalize("NFD", "Jürgen,Müller")
    assert decomposed != "Jürgen,Müller"
    row = _one(tournament, decomposed, "first_name,last_name")
    assert (row.action, row.existing_pk) == ("unchanged", jurgen.pk)
    assert (row.data["first_name"], row.data["last_name"]) == ("Jürgen", "Müller")
    koelner = TeamFactory(league=league, name="Kölner Kicker")
    cell = unicodedata.normalize("NFD", "Kölner Kicker")
    row = _one(tournament, f"Mia,Schulz,{cell}", "first_name,last_name,cannot_host")
    assert row.data["conflict_team_ids"] == [koelner.pk]

    # An existing referee named twice in the file is not overwritten.
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Test", person__last_name="Ref 2"
    )
    result = _parse(
        tournament, "Test,Ref 2,1", "TEST,ref 2,2", header="first_name,last_name,experience"
    )
    assert [r.action for r in result.rows] == ["error", "error"]
    assert all(r.errors["name"].startswith("Duplicate of row") for r in result.rows)
    assert all(r.existing_pk == ref.pk for r in result.rows)


def test_experience_events_organizations_regions_and_consent_cells(tournament):
    for cell, expected in (
        ("-3", None),
        ("5.1", None),
        ("2.55", None),
        ("abc", None),
        ("nan", None),
        ("0", "0.0"),
        ("5", "5.0"),
        ("2,5", "2.5"),
    ):
        row = _one(tournament, f'Mia,Schulz,"{cell}"', "first_name,last_name,experience")
        if expected is None:
            assert "from 0 to 5" in row.errors["experience"], cell
        else:
            assert (row.errors, row.data["experience"]) == ({}, expected), cell
    for cell, expected in (
        ("0", 0),
        ("32767", 32767),
        ("-1", None),
        ("2.5", None),
        ("32768", None),
    ):
        row = _one(tournament, f"Mia,Schulz,{cell}", "first_name,last_name,past_events")
        if expected is None:
            assert "whole number" in row.errors["past_events"], cell
        else:
            assert (row.errors, row.data["past_events"]) == ({}, expected), cell

    row = _one(
        tournament,
        'Mia,Schulz,"Gymnasium  Nord; robo club;gymnasium nord;"',
        "first_name,last_name,organizations",
    )
    assert (row.errors, row.data["organizations"]) == ({}, ["Gymnasium Nord", "robo club"])
    assert split_organizations("Robo Club \n Zilina") == ["Robo Club", "Zilina"]
    json.dumps(row.data)
    many = "; ".join(f"School {i}" for i in range(11))
    result = _parse(
        tournament,
        f"A,One,{many}",
        f"B,Two,{'x' * 121}",
        header="first_name,last_name,organizations",
    )
    assert all("organizations" in row.errors for row in result.rows)

    header = "first_name,last_name,regions"
    for cell, expected in (
        ("Germany", ["germany"]),
        ("Austria; Germany", ["austria", "germany"]),  # the first is home
        ("", []),
    ):
        row = _one(tournament, f'Mia,Schulz,"{cell}"', header)
        assert (row.errors, row.data["regions"]) == ({}, expected), cell
    row = _one(tournament, 'Mia,Schulz,"Austria; Germany"', "first_name,last_name,region")
    assert (row.errors, row.data["regions"]) == ({}, ["austria", "germany"])  # the old header
    for cell in ("Atlantis", "Germany; Atlantis"):
        row = _one(tournament, f'Mia,Schulz,"{cell}"', header)
        assert row.action == "error" and "Not an RCJ region" in row.errors["regions"], cell
    cell = "; ".join(["germany", "austria", "japan", "usa", "india", "france"])
    row = _one(tournament, f'Mia,Schulz,"{cell}"', header)
    assert row.action == "error" and "At most 5" in row.errors["regions"]

    rows = _parse(
        tournament,
        "Mia,Schulz,yes",
        "Tim,Roth,no",
        "Eva,Berg,",
        "Joe,Doe,maybe",
        header="first_name,last_name,notify_consent",
    ).rows
    assert [row.data.get("notify_consent") for row in rows[:3]] == [False, False, False]
    # A new referee has no login email yet, so a "yes" is dropped with a warning.
    assert "notify_consent" in rows[0].warnings
    assert "notify_consent" in rows[3].errors


def test_windows_are_read_in_the_tournament_zone_and_checked_against_its_days(tournament):
    tz = _berlin(tournament, datetime.date(2027, 3, 3), datetime.date(2027, 3, 7))
    header = "first_name,last_name,available_windows"
    row = _one(tournament, 'Mia,Schulz,"2027-03-03 09:00-17:00"', header)
    [[start, end]] = row.data["windows"]
    assert start == "2027-03-03T09:00:00+01:00" and end == "2027-03-03T17:00:00+01:00"
    assert datetime.datetime.fromisoformat(start).astimezone(tz).hour == 9

    for cell, ok in (
        ("2027-03-02 18:00 - 2027-03-03 10:00", True),  # starts the evening before
        ("2027-03-07 22:00 - 2027-03-08 06:00", True),  # ends the morning after
        ("2027-03-01 00:00 - 2027-03-09 00:00", True),  # wider than the whole tournament
        ("2027-03-02 20:00 - 2027-03-03 00:00", False),  # ends exactly when it starts
        ("2027-03-08 00:00-02:00", False),  # starts exactly when it is over
        ("2027-03-01 09:00-17:00", False),
        ("2027-03-09 09:00-17:00", False),
    ):
        row = _one(tournament, f'Mia,Schulz,"{cell}"', header)
        if ok:
            assert row.errors == {}, cell
        else:
            assert "fully outside the tournament" in row.errors["available_windows"], cell

    # Overlapping windows are kept as written and exact repeats dropped; a spelling the
    # grammar does not know is refused.
    row = _one(
        tournament,
        'Mia,Schulz,"2027-03-04 09:00-13:00; 2027-03-04 12:00-16:00; 2027-03-04 9:00 - 13:00"',
        header,
    )
    assert row.errors == {}
    assert [
        tuple(datetime.datetime.fromisoformat(v).astimezone(tz).strftime("%H:%M") for v in pair)
        for pair in row.data["windows"]
    ] == [("09:00", "13:00"), ("12:00", "16:00")]
    for cell in ("03.03.2027 09:00-17:00", "2027-03-04T09:00-12:00", "2027-03-04 22:00-24:30"):
        row = _one(tournament, f'Mia,Schulz,"{cell}"', header)
        assert "Expected" in row.errors["available_windows"], cell
    row = _one(tournament, 'Mia,Schulz,"2027-03-04 17:00-09:00"', header)
    assert "ends before it starts" in row.errors["available_windows"]

    # Overlapping windows warn but do not block.
    row = _one(tournament, 'Mia,Schulz,"2027-03-04 09:00-13:00; 2027-03-04 12:00-16:00"', header)
    assert (row.action, row.errors) == ("create", {})
    assert row.warnings == {
        "available_windows": (
            "Mia Schulz: 2027-03-04 09:00-13:00 and 2027-03-04 12:00-16:00 overlap; "
            'write "2027-03-04 09:00-16:00" if that is one stretch of time. They are kept as '
            "separate windows, and automatic scheduling only assigns a match that fits inside one window."
        )
    }
    assert len(row.data["windows"]) == 2  # stored as written, not merged
    # Each clashing group is named; separate windows are quiet.
    row = _one(
        tournament,
        'Mia,Schulz,"2027-03-04 12:00-16:00; 2027-03-04 09:00-13:00; 2027-03-04 15:00-17:00; '
        '2027-03-05 09:00-10:00; 2027-03-06 08:00-09:00; 2027-03-06 08:30-08:45"',
        header,
    )
    warning = row.warnings["available_windows"]
    assert (
        "2027-03-04 09:00-13:00 and 2027-03-04 12:00-16:00 and 2027-03-04 15:00-17:00 overlap; "
        'write "2027-03-04 09:00-17:00"'
    ) in warning
    assert 'write "2027-03-06 08:00-09:00"' in warning
    assert "2027-03-05" not in warning
    quiet = _one(tournament, 'Mia,Schulz,"2027-03-04 09:00-12:00; 2027-03-04 13:00-16:00"', header)
    assert quiet.warnings == {}

    # A clock change inside the tournament: Berlin springs forward on 2027-03-28.
    _berlin(tournament, datetime.date(2027, 3, 27), datetime.date(2027, 3, 29))
    row = _one(
        tournament,
        'Mia,Schulz,"2027-03-27 09:00-10:00; 2027-03-29 09:00-10:00; 2027-03-27 22:00 - 2027-03-28 06:00"',
        header,
    )
    starts = [datetime.datetime.fromisoformat(s) for s, _ in row.data["windows"]]
    assert [s.astimezone(datetime.UTC).hour for s in starts] == [8, 7, 21]
    overnight_start, overnight_end = (
        datetime.datetime.fromisoformat(v) for v in row.data["windows"][2]
    )
    assert overnight_end - overnight_start == datetime.timedelta(hours=7)
    row = _one(tournament, 'Mia,Schulz,"2027-03-28 02:30-04:00"', header)
    assert row.action == "error"
    assert "doesn't exist in Europe/Berlin" in row.errors["available_windows"]


@pytest.mark.sweep
def test_ambiguous_fall_back_time_reads_as_its_first_occurrence():
    tz = zoneinfo.ZoneInfo("Europe/Berlin")  # 2027-10-31 03:00 CEST goes back to 02:00 CET
    ((start, _end),) = parse_windows("2027-10-31 02:30-04:00", tz)
    assert start.astimezone(datetime.UTC) == datetime.datetime(
        2027, 10, 31, 0, 30, tzinfo=datetime.UTC
    )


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
