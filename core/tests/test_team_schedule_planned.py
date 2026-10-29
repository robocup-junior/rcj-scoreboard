"""A team sees the Swiss rounds planned ahead as a time window, never an opponent (#378)."""

import datetime

import pytest

from core.team_schedule import team_schedule
from soccer import scheduling
from soccer.fixtures import generate_swiss_round
from soccer.models import STAGE_TYPE_SWISS
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import open_field, slot_25

pytestmark = pytest.mark.django_db


def _team_of(stage):
    return stage.entries.select_related("team").first().team


def test_unscheduled_planned_rounds_are_listed_as_not_yet_scheduled():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    generate_swiss_round(stage)
    team = _team_of(stage)

    schedule = team_schedule(team, include_results=True)

    rounds = [
        r.round for r in schedule["unscheduled"] if "Round" in r.round and "not yet" in r.round
    ]
    assert rounds == ["Round 2 (not yet scheduled)", "Round 3 (not yet scheduled)"]
    assert all("opponent and table to be decided" in r.title for r in schedule["unscheduled"][-2:])


def test_scheduled_planned_round_shows_its_window_without_opponent():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    generate_swiss_round(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=0)
    team = _team_of(stage)

    stage.status = "open"
    stage.save()
    for public in (False, True):
        schedule = team_schedule(team, public=public)
        rows = [r for part in schedule.values() for r in part if r.round.startswith("Round 2")]
        [row] = rows
        assert " · between " in row.round and " and " in row.round
        assert row.venue == "To be decided"
        assert "vs" not in row.title
