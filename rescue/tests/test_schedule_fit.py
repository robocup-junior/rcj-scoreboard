"""The generator with ``calendar_fit``: runs keep clear of the tournament calendar."""

import random
import zoneinfo
from datetime import datetime, time, timedelta

import pytest

from core.models import TeamEvent
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.schedule_fit import calendar_fit
from rescue.schedule_generator import generate_schedule
from rescue.tests.factories import RescueFieldFactory
from rescue.tests.views_helpers import _run_stage
from soccer.models import FieldAvailability
from tests.world import module_world

pytestmark = pytest.mark.django_db

SLOT = 20
BREAK = 15


class Setup:
    """4 teams, 2 fields, 2 rounds of 20 minutes on one day, starting 09:00."""

    def __init__(self):
        self.tournament = TournamentFactory()
        self.stage = _run_stage(self.tournament)
        self.teams = [TeamFactory(league=self.stage.league, name=n) for n in "ABCD"]
        self.fields = [RescueFieldFactory(tournament=self.tournament) for _ in range(2)]
        self.tz = zoneinfo.ZoneInfo(self.tournament.timezone)

    def at(self, hour, minute=0):
        return datetime.combine(self.tournament.start_date, time(hour, minute), tzinfo=self.tz)

    def item(self, start, end, **kwargs):
        row = TeamEvent.objects.create(
            tournament=self.tournament, name="Item", starts_at=start, ends_at=end, **kwargs
        )
        return row

    def generate(self, *, fit=True, slot=SLOT):
        return generate_schedule(
            teams=[t.name for t in self.teams],
            rounds=["R1", "R2"],
            fields=[f.name for f in self.fields],
            maps=["M1", "M2"],
            slot_minutes=[slot, slot],
            break_minutes=BREAK,
            start_time=self.at(9),
            rng=random.Random(1),
            fit=calendar_fit(self.stage, self.teams, self.fields) if fit else None,
        )


world = module_world(Setup)  # the tournament, stage, teams and fields, built once


def _overlaps(run, start, end):
    return run.start_time < end and start < run.start_time + timedelta(minutes=SLOT)


@pytest.mark.sweep
def test_runs_skip_a_league_wide_avoid_item_and_continue_after_it(world):
    s = world
    s.item(s.at(9, 20), s.at(10), scheduling="avoid")
    runs = s.generate()
    assert not any(_overlaps(r, s.at(9, 20), s.at(10)) for r in runs)
    assert any(r.start_time >= s.at(10) for r in runs)


def test_runs_stay_inside_the_hours_of_their_field(world):
    s = world
    for field in s.fields:
        FieldAvailability.objects.create(
            field=field, date=s.tournament.start_date, starts_at=time(10), ends_at=time(14)
        )
    runs = s.generate()
    assert min(r.start_time for r in runs) == s.at(10)
    assert all(r.start_time + timedelta(minutes=SLOT) <= s.at(14) for r in runs)


def test_a_team_in_a_timed_item_gets_no_run_during_it(world):
    s = world
    s.item(s.at(9), s.at(9, 40), kind="interview").teams.set([s.teams[0]])
    runs = s.generate()
    assert not any(r.team_name == "A" and _overlaps(r, s.at(9), s.at(9, 40)) for r in runs)
    assert any(r.team_name == "A" and r.start_time >= s.at(9, 40) for r in runs)


@pytest.mark.sweep
def test_with_nothing_on_the_calendar_the_times_are_the_plain_grid(world):
    s = world
    assert s.generate() == s.generate(fit=False)


@pytest.mark.sweep
def test_a_round_of_twelve_minute_runs_stays_back_to_back_off_the_five_minute_grid(world):
    runs = world.generate(slot=12)
    r1 = sorted({r.start_time for r in runs if r.round_name == "R1"})
    assert [t.strftime("%H:%M") for t in r1] == ["09:00", "09:12"]
    # R1 ends 09:24; + 15 = 09:39, rounded up to 09:40.
    assert _round_two_start(runs).strftime("%H:%M") == "09:40"


def _round_two_start(runs):
    return min(r.start_time for r in runs if r.round_name == "R2")


@pytest.mark.sweep
def test_round_two_follows_round_one_after_the_break(world):
    s = world  # R1 09:00-09:40, then the break
    assert _round_two_start(s.generate()) == s.at(9, 40 + BREAK)


@pytest.mark.sweep
def test_a_break_ending_inside_an_avoid_item_starts_the_round_at_its_end(world):
    s = world
    s.item(s.at(9, 50), s.at(10, 10), scheduling="avoid")
    assert _round_two_start(s.generate()) == s.at(10, 10)


def test_a_round_that_would_overlap_an_avoid_item_after_the_break_starts_after_it(world):
    s = world  # the break ends 09:55; a 20-minute run would reach into 10:00-10:20
    s.item(s.at(10), s.at(10, 20), scheduling="avoid")
    assert _round_two_start(s.generate()) == s.at(10, 20)
