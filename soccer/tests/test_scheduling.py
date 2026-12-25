"""Unit tests for the auto-placement building blocks in ``soccer.schedule.timing`` and
``soccer.schedule.occupancy``."""

import datetime

import pytest

from core.tests.factories import StageFactory
from soccer.schedule.occupancy import _build_preload, _earliest_valid_start, _ref_eligible_for_slot
from soccer.schedule.timing import MatchTiming, effective_match_timing
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import MIN25, eligible_referee, scheduled_match
from tests.audit_guard import unlogged_writes
from tests.facets import scenario
from tests.helpers import change

pytestmark = pytest.mark.sweep


def _dt(h, m=0, s=0):
    return datetime.datetime(2026, 5, 1, h, m, s, tzinfo=datetime.UTC)


@pytest.mark.parametrize(
    "override_seconds, expected_seconds",
    [
        (None, (2400, 600, 300)),
        (1020, (1020, 510, 0)),
        (1021, (1021, 510, 0)),
        (0, (0, 600, 300)),
        (1, (1, 1, 0)),
    ],
)
def facet_effective_match_timing(override_seconds, expected_seconds):
    match = MatchFactory(
        duration=None if override_seconds is None else datetime.timedelta(seconds=override_seconds)
    )
    timing = effective_match_timing(match)
    slot, period, half_time = (datetime.timedelta(seconds=x) for x in expected_seconds)
    assert timing == MatchTiming(slot, period, half_time)
    if slot >= datetime.timedelta(seconds=2):
        assert timing.play_duration + timing.half_time_duration <= timing.slot_duration


# Window 09:00-12:00, 25-minute match, 5-minute field break unless the row overrides.
def facet_earliest_valid_start():
    for window_start, field_busy, expected in [
        (_dt(9, 0, 13), [], _dt(9, 1)),  # rounds up to the whole minute
        (_dt(9, 40), [(_dt(10), _dt(10, 25))], _dt(10, 25)),  # the end hits the blocker
        (_dt(9, 30), [(_dt(10), _dt(10, 25))], _dt(9, 30)),  # fits before it
        (_dt(10, 29), [(_dt(10), _dt(10, 25))], _dt(10, 29)),  # after it
    ]:
        for busy in (field_busy, list(reversed(field_busy))):
            got = _earliest_valid_start(window_start, _dt(12), MIN25, busy)
            assert got == expected, (window_start, busy)


def _inactive(ref, match):
    change(ref, active=False)


def _no_league(ref, match):
    ref.league_eligibilities.all().delete()


def _no_availability(ref, match):
    ref.person.availability.all().delete()


def _short_availability(ref, match):
    with unlogged_writes("test data: a short availability window"):
        ref.person.availability.update(
            ends_at=match.scheduled_start + datetime.timedelta(minutes=10)
        )


def _home_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)


def _away_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)


def _double_booked(ref, match):
    other = scheduled_match(StageFactory(league=match.stage.league))
    MatchRefereeFactory(match=other, referee=ref)


@pytest.mark.parametrize(
    "breakage, eligible",
    [
        (_inactive, False),
        (_no_league, False),
        (_no_availability, False),
        (_short_availability, False),
        (_home_conflict, False),
        (_away_conflict, False),
        (_double_booked, False),
    ],
)
def facet_ref_eligible_for_slot_variant(stage, breakage, eligible):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    if breakage:
        breakage(ref, match)
    ref.refresh_from_db()
    state = _build_preload(stage)
    got = _ref_eligible_for_slot(ref, match, match.scheduled_start, MIN25, state)
    assert got is eligible


test_scheduling_building_blocks = pytest.mark.django_db(scenario("stage"))
