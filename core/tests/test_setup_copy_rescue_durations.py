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


def test_round_slot_length_is_preserved_in_the_copy_and_on_the_team_schedule():
    """Two rounds with their own lengths copy over, and a run in the copy takes its round's length."""
    source, target = TournamentFactory(), TournamentFactory()
    stage = _main_stage(source)
    RescueRoundFactory(stage=stage, name="Default round")
    RescueRoundFactory(stage=stage, name="Configured round", slot_minutes=30)
    copy_setup(source, target)
    assert dict(
        RescueRound.objects.filter(stage__league__tournament=target).values_list(
            "name", "slot_minutes"
        )
    ) == {"Default round": 12, "Configured round": 30}
    assert not RescueRun.objects.filter(stage__league__tournament=target).exists()

    stage = target.leagues.get().stages.get(name="Main competition")
    stage.status = "open"
    stage.save()
    team = TeamFactory(league=stage.league)
    start = dt.datetime.combine(target.start_date, dt.time(10), dt.UTC)
    for name, minutes in (("Default round", 12), ("Configured round", 30)):
        run = RescueRunFactory(
            stage=stage, team=team, round=stage.rescue_rounds.get(name=name), start_time=start
        )
        rows = team_schedule(team)
        (appointment,) = [
            row
            for group in ("past", "upcoming", "unscheduled")
            for row in rows.get(group, ())
            if row.key == f"run-{run.pk}"
        ]
        assert appointment.ends == start + dt.timedelta(minutes=minutes), name
