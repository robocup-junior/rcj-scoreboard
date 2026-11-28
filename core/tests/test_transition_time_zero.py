"""A transition time of 0 means back-to-back items, not the 15 minute default."""

import datetime
from types import SimpleNamespace

import pytest

from core import audience
from core.team_events.writes import probe_items, transition_of
from core.tests.factories import TeamFactory
from soccer.schedule.timing import effective_match_duration
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def _back_to_back(tournament, league):
    """A match of the team ends at 10:xx; probe an interview of the team starting right then."""
    team = TeamFactory(league=league)
    match = MatchFactory(
        stage__league=league, home_team=team, scheduled_start=at(tournament, 10, 0)
    )
    start = match.scheduled_start + effective_match_duration(match)
    data = {
        "name": "Interview",
        "kind": "interview",
        "audience": audience.from_values([f"t:{team.pk}"], tournament),
    }
    item = {"start": start, "end": start + datetime.timedelta(minutes=10), "tables": []}
    return probe_items(tournament, data, [item])


def _set_transition(tournament, minutes):
    template = tournament.schedule_template
    template.transition_minutes = minutes
    template.save()


def test_zero_transition_gives_no_gap(tournament):
    _set_transition(tournament, 0)
    assert transition_of(tournament) == datetime.timedelta(0)


def test_a_template_without_a_value_or_no_template_gives_15_minutes():
    no_template = SimpleNamespace()
    assert transition_of(no_template) == datetime.timedelta(minutes=15)
    unset = SimpleNamespace(schedule_template=SimpleNamespace(transition_minutes=None))
    assert transition_of(unset) == datetime.timedelta(minutes=15)


def test_back_to_back_items_of_a_team_are_clear_with_transition_zero(tournament, league):
    _set_transition(tournament, 0)
    assert not any(_back_to_back(tournament, league).values())


def test_back_to_back_items_of_a_team_warn_with_transition_15(tournament, league):
    _set_transition(tournament, 15)
    assert all(_back_to_back(tournament, league).values())
