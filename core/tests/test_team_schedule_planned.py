"""A team sees the Swiss rounds planned ahead as a time window, never an opponent (#378)."""

import datetime

import pytest

from core.teams.schedule import team_schedule
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_SWISS
from soccer.schedule import autoplace as scheduling
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import open_field, slot_25, with_referees

pytestmark = pytest.mark.django_db


def publish_stage(stage):
    from soccer.models import Match
    from soccer.publish.matches import publish_quietly

    publish_quietly(Match.objects.filter(stage=stage))


def _team_of(stage):
    return stage.entries.select_related("team").first().team


def test_planned_rounds_show_as_not_yet_scheduled_then_as_a_window_without_an_opponent():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    generate_fixtures(stage)
    team = _team_of(stage)
    # Planned rounds show once their matches are published; an internal round shows nothing.
    assert team_schedule(team)["unscheduled"] == []
    publish_stage(stage)
    schedule = team_schedule(team)
    rounds = [
        r.round for r in schedule["unscheduled"] if "Round" in r.round and "not yet" in r.round
    ]
    assert rounds == ["Round 2 (not yet scheduled)", "Round 3 (not yet scheduled)"]
    assert all("opponent and field to be decided" in r.title for r in schedule["unscheduled"][-2:])

    # Once scheduled, a planned round shows its window, never the opponent or the field.
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    generate_fixtures(stage)
    scheduling.autoplace_stage(with_referees(stage, 0))
    team = _team_of(stage)
    publish_stage(stage)
    for public in (False, True):
        schedule = team_schedule(team, public=public)
        rows = [r for part in schedule.values() for r in part if r.round.startswith("Round 2")]
        [row] = rows
        assert " · between " in row.round and " and " in row.round
        assert row.venue == "To be decided"
        assert "vs" not in row.title
