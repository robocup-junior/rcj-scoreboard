"""Copying Rescue setup preserves each round's configured reservation length."""

import datetime as dt

import pytest

from core.setup.copy_tournament import copy_setup
from core.teams.schedule import team_schedule
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRound, RescueRun
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db


def _main_stage(tournament):
    league = _rescue_league(tournament)
    provision_rescue_league(league, "line")
    return league.stages.get(name="Main competition")


@pytest.mark.parametrize("minutes", [12, 20, 30])
def test_round_slot_duration_is_preserved_in_copied_setup(minutes):
    source, target = TournamentFactory(), TournamentFactory()
    stage = _main_stage(source)
    RescueRoundFactory(stage=stage, name="Default round")
    RescueRoundFactory(stage=stage, name="Configured round", slot_minutes=minutes)
    copy_setup(source, target)
    assert dict(
        RescueRound.objects.filter(stage__league__tournament=target).values_list(
            "name", "slot_minutes"
        )
    ) == {
        "Default round": 12,
        "Configured round": minutes,
    }
    assert not RescueRun.objects.filter(stage__league__tournament=target).exists()


@pytest.mark.parametrize("minutes", [12, 30])
def test_new_target_run_uses_the_copied_round_length_on_the_team_schedule(minutes):
    source, target = TournamentFactory(), TournamentFactory()
    RescueRoundFactory(stage=_main_stage(source), name="Run round", slot_minutes=minutes)
    copy_setup(source, target)
    stage = target.leagues.get().stages.get(name="Main competition")
    stage.status = "open"
    stage.save()
    team = TeamFactory(league=stage.league)
    start = dt.datetime.combine(target.start_date, dt.time(10), dt.UTC)
    run = RescueRunFactory(
        stage=stage, team=team, round=stage.rescue_rounds.get(name="Run round"), start_time=start
    )
    rows = team_schedule(team)
    (appointment,) = [
        row
        for group in ("past", "upcoming", "unscheduled")
        for row in rows.get(group, ())
        if row.key == f"run-{run.pk}"
    ]
    assert appointment.ends == start + dt.timedelta(minutes=minutes)
