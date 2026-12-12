"""The slot grid, manual times and per-match slot lengths (#388 B2)."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry

from core.forms.schedule_template import ScheduleTemplateForm
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from soccer.models import LeagueScheduleOverrides, Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.forms import MatchScheduleForm, ShiftMinutesForm
from soccer.schedule.grid import Grid, is_five_minute_mark, resolve_anchor
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match

pytestmark = pytest.mark.django_db

MIN = datetime.timedelta(minutes=1)
UTC = datetime.UTC


def _dt(hour, minute=0):
    return datetime.datetime(2026, 11, 28, hour, minute, tzinfo=UTC)


def _starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


# --- the pure grid ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (_dt(8, 0), _dt(9, 0)),  # before the anchor: the first slot
        (_dt(9, 0), _dt(9, 0)),
        (_dt(9, 1), _dt(9, 40)),
        (_dt(9, 40), _dt(9, 40)),
        (_dt(10, 21), _dt(11, 0)),
    ],
)
def test_snap_up(moment, expected):
    assert Grid(_dt(9), 40 * MIN).snap_up(moment) == expected


def test_points_inside_a_window():
    grid = Grid(_dt(9), 40 * MIN)
    assert list(grid.points(_dt(9, 30), _dt(11))) == [_dt(9, 40), _dt(10, 20)]


def test_anchor_resolution_order():
    nine, ten = datetime.time(9), datetime.time(10)
    assert resolve_anchor(league_anchor=ten, tournament_anchor=nine, window_starts=[nine]) == ten
    assert resolve_anchor(league_anchor=None, tournament_anchor=ten, window_starts=[nine]) == ten
    assert (
        resolve_anchor(league_anchor=None, tournament_anchor=None, window_starts=[ten, nine])
        == nine
    )
    assert resolve_anchor(league_anchor=None, tournament_anchor=None, window_starts=[]) is None


def test_five_minute_marks():
    kolkata = zoneinfo.ZoneInfo("Asia/Kolkata")
    assert is_five_minute_mark(datetime.datetime(2026, 11, 28, 10, 5, tzinfo=kolkata))
    assert not is_five_minute_mark(datetime.datetime(2026, 11, 28, 10, 7, tzinfo=kolkata))
    assert not is_five_minute_mark(datetime.datetime(2026, 11, 28, 10, 5, 30, tzinfo=kolkata))


# --- auto-place on the grid ---------------------------------------------------------


def test_auto_placed_starts_are_on_the_grid_from_the_first_opening(tournament, league, stage):
    open_field(tournament, start=datetime.time(9, 10), end=datetime.time(13))
    matches = [pending_match(stage, duration=None) for _ in range(3)]
    autoplace_stage(stage, n_referees_per_match=0)
    assert _starts(*matches) == [
        at(tournament, 9, 10),
        at(tournament, 9, 50),
        at(tournament, 10, 30),
    ]


def test_league_anchor_is_used(tournament, league, stage):
    LeagueScheduleOverrides.objects.create(league=league, grid_anchor=datetime.time(9, 15))
    open_field(tournament)
    matches = [pending_match(stage, duration=None) for _ in range(2)]
    autoplace_stage(stage, n_referees_per_match=0)
    assert _starts(*matches) == [at(tournament, 9, 15), at(tournament, 9, 55)]


def test_tournament_default_anchor_applies_to_leagues_without_their_own(tournament, league, stage):
    template = tournament.schedule_template
    template.grid_anchor = datetime.time(9, 30)
    template.save()
    open_field(tournament)
    match = pending_match(stage, duration=None)
    autoplace_stage(stage, n_referees_per_match=0)
    assert _starts(match) == [at(tournament, 9, 30)]


def test_each_league_keeps_its_own_grid_on_a_shared_field(tournament, league, stage):
    other_league = LeagueFactory(tournament=tournament)
    other_stage = StageFactory(league=other_league)
    LeagueScheduleOverrides.objects.create(league=league, grid_anchor=datetime.time(9))
    LeagueScheduleOverrides.objects.create(
        league=other_league, grid_anchor=datetime.time(9, 20), match_duration=30 * MIN
    )
    open_field(tournament)
    first = pending_match(stage, duration=None)
    autoplace_stage(stage, n_referees_per_match=0)
    second = pending_match(other_stage, duration=None)
    autoplace_stage(other_stage, n_referees_per_match=0)
    # The first league holds 09:00-09:40; the second league's grid (09:20, 09:50, ...) joins at 09:50.
    assert _starts(first, second) == [at(tournament, 9), at(tournament, 9, 50)]


def test_a_longer_per_match_slot_pushes_the_next_match_to_the_next_grid_point(
    tournament, league, stage
):
    open_field(tournament)
    long_match = pending_match(stage, duration=50 * MIN)
    next_match = pending_match(stage, duration=None)
    autoplace_stage(stage, n_referees_per_match=0)
    # 09:00-09:50 occupied; the 40-minute grid has 09:40 (taken) and 10:20.
    assert _starts(long_match, next_match) == [at(tournament, 9), at(tournament, 10, 20)]


def test_half_hour_zone_grid(tournament):
    kolkata = TournamentFactory(
        timezone="Asia/Kolkata",
        start_date=datetime.date(2026, 11, 28),
        end_date=datetime.date(2026, 11, 28),
    )
    league = LeagueFactory(tournament=kolkata)
    stage = StageFactory(league=league)
    open_field(kolkata, start=datetime.time(9, 30))
    matches = [pending_match(stage, duration=None) for _ in range(2)]
    autoplace_stage(stage, n_referees_per_match=0)
    assert _starts(*matches) == [at(kolkata, 9, 30), at(kolkata, 10, 10)]
    assert _starts(*matches)[0].astimezone(UTC).minute == 0  # 09:30 IST is 04:00 UTC


def test_anchor_is_per_day(tournament, league, stage):
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(9, 40))
    day2 = tournament.start_date + datetime.timedelta(days=1)
    FieldAvailabilityFactory(
        field=field, date=day2, starts_at=datetime.time(10, 5), ends_at=datetime.time(12)
    )
    matches = [pending_match(stage, duration=None) for _ in range(2)]
    autoplace_stage(stage, n_referees_per_match=0)
    # Day one holds one slot; day two's grid starts at that day's first opening.
    second_day = datetime.datetime.combine(
        day2, datetime.time(10, 5), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    assert _starts(*matches) == [at(tournament, 9), second_day]


# --- the schedule settings and league forms -----------------------------------------


def _template_payload(template, **extra):
    return {
        "default_match_duration_minutes": 40,
        "default_period_duration_minutes": 10,
        "default_half_time_duration_minutes": 5,
        "referees_per_match": 1,
        "autoplace_enabled": "on",
        **extra,
    }


def test_setting_the_start_for_all_leagues_writes_the_same_anchor(tournament, league):
    other = LeagueFactory(tournament=tournament)
    LeagueScheduleOverrides.objects.create(
        league=other, grid_anchor=datetime.time(11), match_duration=45 * MIN
    )
    form = ScheduleTemplateForm(
        _template_payload(
            tournament.schedule_template, grid_anchor="09:00", apply_grid_anchor_to_leagues="on"
        ),
        instance=tournament.schedule_template,
    )
    assert form.is_valid(), form.errors
    form.save()
    tournament.schedule_template.refresh_from_db()
    assert tournament.schedule_template.grid_anchor == datetime.time(9)
    anchors = {
        o.league_id: (o.grid_anchor, o.match_duration)
        for o in LeagueScheduleOverrides.objects.all()
    }
    assert anchors[league.pk] == (datetime.time(9), None)
    assert anchors[other.pk] == (datetime.time(9), 45 * MIN)


def test_the_default_start_alone_leaves_league_starts_alone(tournament, league):
    LeagueScheduleOverrides.objects.create(league=league, grid_anchor=datetime.time(11))
    form = ScheduleTemplateForm(
        _template_payload(tournament.schedule_template, grid_anchor="09:00"),
        instance=tournament.schedule_template,
    )
    assert form.is_valid(), form.errors
    form.save()
    assert LeagueScheduleOverrides.objects.get(league=league).grid_anchor == datetime.time(11)


def test_an_emptied_grid_start_stays_empty_and_each_day_starts_at_its_first_opening(
    tournament, league, stage
):
    template = tournament.schedule_template
    template.grid_anchor = datetime.time(9)
    template.save()
    # The host empties Grid start and saves; later someone changes only the half-time.
    for payload in (
        _template_payload(template, grid_anchor=""),
        _template_payload(template, grid_anchor="", default_half_time_duration_minutes=6),
    ):
        form = ScheduleTemplateForm(payload, instance=template)
        assert form.is_valid(), form.errors
        form.save()
        template.refresh_from_db()
        assert template.grid_anchor is None
        assert ScheduleTemplateForm(instance=template)["grid_anchor"].value() is None
    # Blank: each day's first slot is that day's earliest opening (10:00, then 08:30).
    field = open_field(tournament, start=datetime.time(10), end=datetime.time(10, 40))
    day2 = tournament.start_date + datetime.timedelta(days=1)
    FieldAvailabilityFactory(
        field=field, date=day2, starts_at=datetime.time(8, 30), ends_at=datetime.time(12)
    )
    matches = [pending_match(stage, duration=None) for _ in range(2)]
    autoplace_stage(stage, n_referees_per_match=0)
    second_day = datetime.datetime.combine(
        day2, datetime.time(8, 30), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    assert _starts(*matches) == [at(tournament, 10), second_day]


def test_a_day_with_no_opening_gets_no_grid_start_in_the_calendar(league):
    """Blank grid start and no field open that day: nothing to start from, so no anchor is sent
    (the calendar then draws its plain 15-minute lines instead of guessing a start)."""
    from soccer.calendar.feed import SoccerFeed

    grid = SoccerFeed().grid(league, {"2026-11-28": [datetime.time(10)], "2026-11-29": []})
    assert grid["anchors"] == {"2026-11-28": 600}


# --- manual times and batch shifts ---------------------------------------------------


def _form(match, field, start, **extra):
    payload = {
        "version": match.version,
        "scheduled_start": start,
        "field": field.pk,
        **extra,
    }
    return MatchScheduleForm(payload, match=match)


def test_an_existing_off_grid_match_stays_editable_on_other_fields(stage):
    tournament = stage.league.tournament
    odd = at(tournament, 10, 32)
    match = scheduled_match(stage, start=odd, field=open_field(tournament))
    other_field = open_field(tournament)
    day = tournament.start_date  # the factory's tournament moves with today's date
    form = _form(match, other_field, f"{day}T10:32")
    assert form.is_valid(), form.errors


@pytest.mark.parametrize(("minutes", "valid"), [(7, True), (15, True), (-10, True), (0, False)])
def test_batch_shift_takes_any_nonzero_number_of_minutes(minutes, valid):
    assert ShiftMinutesForm({"minutes": minutes}).is_valid() is valid


# --- per-match slot length ----------------------------------------------------------


def test_slot_length_field_writes_the_match_duration_and_is_logged(stage, host):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, duration=None)
    form = _form(match, field, f"{tournament.start_date}T09:00", slot_minutes="50")
    assert form.is_valid(), form.errors
    cleaned = form.cleaned_data
    change_schedule(
        [
            ScheduleChange(
                match,
                match.version,
                cleaned["scheduled_start"],
                field,
                None,
                cleaned["slot_minutes"],
            )
        ],
        actor=host,
    )
    match.refresh_from_db()
    assert match.duration == 50 * MIN
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("pk")
    assert "duration" in entry.changes_dict


def test_a_longer_slot_runs_through_the_conflict_check(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, duration=None)
    other = scheduled_match(
        StageFactory(league=stage.league), field=field, start=at(tournament, 9, 40), duration=None
    )
    for legacy in (match, other):  # new matches get a duration; legacy rows may be null
        legacy.duration = None
        legacy.save()
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule(
            [ScheduleChange(match, match.version, match.scheduled_start, field, None, 50 * MIN)]
        )
    assert "The field is already used by another match" in " ".join(error.value.errors)
    match.refresh_from_db()
    assert match.duration is None


def test_blank_slot_clears_it_and_absent_slot_keeps_it(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, duration=50 * MIN)
    absent = _form(match, field, "2026-11-28T09:00")
    assert absent.is_valid()
    change = ScheduleChange(
        match, match.version, at(tournament, 9), field, None, absent.cleaned_data["slot_minutes"]
    )
    change_schedule([change])
    match.refresh_from_db()
    assert match.duration == 50 * MIN
    blank = _form(match, field, "2026-11-28T09:00", slot_minutes="")
    assert blank.is_valid() and blank.cleaned_data["slot_minutes"] is None
    change_schedule([ScheduleChange(match, match.version, at(tournament, 9), field, None, None)])
    match.refresh_from_db()
    assert match.duration is None
