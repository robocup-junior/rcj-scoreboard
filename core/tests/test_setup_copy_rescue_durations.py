"""Copying Rescue setup preserves each round's configured reservation length."""

import datetime as dt

import pytest

from core.setup.copy_tournament import copy_setup
from core.teams.schedule import team_schedule
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.models import RescueRound, RescueRun
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("minutes", [12, 20, 30])
def test_round_slot_duration_is_preserved_in_copied_setup(minutes):
    source, target = TournamentFactory(), TournamentFactory()
    RescueRoundFactory(tournament=source, name="Default round")
    RescueRoundFactory(tournament=source, name="Configured round", slot_minutes=minutes)
    copy_setup(source, target)
    assert dict(
        RescueRound.objects.filter(tournament=target).values_list("name", "slot_minutes")
    ) == {
        "Default round": 12,
        "Configured round": minutes,
    }
    assert not RescueRun.objects.filter(stage__league__tournament=target).exists()


@pytest.mark.parametrize("minutes", [12, 30])
def test_new_target_run_uses_the_copied_round_length_on_the_team_schedule(minutes):
    source, target = TournamentFactory(), TournamentFactory()
    RescueRoundFactory(tournament=source, name="Run round", slot_minutes=minutes)
    copy_setup(source, target)
    league = _rescue_league(target)
    stage = _run_stage(league=league, status="open")
    team = TeamFactory(league=league)
    start = dt.datetime.combine(target.start_date, dt.time(10), dt.UTC)
    run = RescueRunFactory(
        stage=stage, team=team, round=target.rescue_rounds.get(name="Run round"), start_time=start
    )
    rows = team_schedule(team)
    (appointment,) = [
        row
        for group in ("past", "upcoming", "unscheduled")
        for row in rows.get(group, ())
        if row.key == f"run-{run.pk}"
    ]
    assert appointment.ends == start + dt.timedelta(minutes=minutes)
