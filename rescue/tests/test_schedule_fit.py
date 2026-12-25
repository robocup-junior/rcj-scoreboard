"""The generator with ``calendar_fit``: runs keep clear of the tournament calendar."""

import random
from datetime import time, timedelta

import pytest

from core.models import TeamEvent
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.schedule_generator import generate_schedule
from rescue.schedule_plan import calendar_fit
from rescue.tests.factories import RescueFieldFactory
from rescue.tests.views_helpers import _run_stage
from soccer.models import FieldAvailability
from tests.helpers import at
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

    def item(self, start, end, **kwargs):
        row = TeamEvent.objects.create(
            tournament=self.tournament, name="Item", starts_at=start, ends_at=end, **kwargs
        )
        return row

    def generate(self, *, fit=True, slot=SLOT):
        return generate_schedule(
            teams=self.teams,
            rounds=["R1", "R2"],
            fields=self.fields,
            maps=["M1", "M2"],
            slot_minutes=[slot, slot],
            break_minutes=BREAK,
            start_time=at(self.tournament, 9),
            rng=random.Random(1),
            fit=calendar_fit(self.stage, self.teams, self.fields) if fit else None,
        )


world = module_world(Setup)  # the tournament, stage, teams and fields, built once


def _overlaps(run, start, end):
    return run.start < end and start < run.start + timedelta(minutes=SLOT)


@pytest.mark.sweep
def test_runs_skip_a_league_wide_avoid_item_and_continue_after_it(world):
    s = world
    s.item(at(s.tournament, 9, 20), at(s.tournament, 10), scheduling="avoid")
    runs = s.generate()
    assert not any(_overlaps(r, at(s.tournament, 9, 20), at(s.tournament, 10)) for r in runs)
    assert any(r.start >= at(s.tournament, 10) for r in runs)


def test_runs_stay_inside_the_hours_of_their_field(world):
    s = world
    for field in s.fields:
        FieldAvailability.objects.create(
            field=field, date=s.tournament.start_date, starts_at=time(10), ends_at=time(14)
        )
    runs = s.generate()
    assert min(r.start for r in runs) == at(s.tournament, 10)
    assert all(r.start + timedelta(minutes=SLOT) <= at(s.tournament, 14) for r in runs)


def test_a_team_in_a_timed_item_gets_no_run_during_it(world):
    s = world
    s.item(at(s.tournament, 9), at(s.tournament, 9, 40), kind="interview").teams.set([s.teams[0]])
    runs = s.generate()
    assert not any(
        r.team == s.teams[0] and _overlaps(r, at(s.tournament, 9), at(s.tournament, 9, 40))
        for r in runs
    )
    assert any(r.team == s.teams[0] and r.start >= at(s.tournament, 9, 40) for r in runs)


@pytest.mark.sweep
@pytest.mark.parametrize("fit", [True, False])
def test_a_round_of_twelve_minute_runs_stays_back_to_back_off_the_five_minute_grid(world, fit):
    runs = world.generate(slot=12, fit=fit)
    r1 = sorted({r.start for r in runs if r.round == "R1"})
    assert [t.strftime("%H:%M") for t in r1] == ["09:00", "09:12"]
    # R1 ends 09:24; + 15 = 09:39, rounded up to 09:40.
    assert _round_two_start(runs).strftime("%H:%M") == "09:40"


def _round_two_start(runs):
    return min(r.start for r in runs if r.round == "R2")


@pytest.mark.parametrize("starts", [(10, 0), (9, 45)], ids=["ahead", "running"])
def test_a_round_that_would_overlap_an_avoid_item_after_the_break_starts_after_it(world, starts):
    s = world  # the break ends 09:55: the item is on, or a 20-minute run would reach into it
    s.item(at(s.tournament, *starts), at(s.tournament, 10, 20), scheduling="avoid")
    assert _round_two_start(s.generate()) == at(s.tournament, 10, 20)
