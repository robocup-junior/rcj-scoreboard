"""Referee import parser: diffs, file shapes, names, windows, organizations and regions."""

import datetime
import io
import json
import zoneinfo
from decimal import Decimal

import pytest

from core.referees.csv_import import (
    LEGACY_POSITION_WARNING,
    parse_referee_file,
    parse_windows,
)
from core.tests.factories import TeamFactory
from core.tests.referee_import_parser_helpers import HEADER, _day, _parse, _tz
from core.tests.referee_import_parser_helpers import vis as vis
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)

pytestmark = pytest.mark.django_db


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
