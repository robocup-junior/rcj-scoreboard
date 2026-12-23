"""Unit tests for the auto-placement building blocks in ``soccer.schedule.timing`` and
``soccer.schedule.occupancy``."""

import datetime

import pytest

from core.tests.factories import StageFactory
from soccer.schedule.occupancy import _build_preload, _ref_eligible_for_slot
from soccer.schedule.occupancy import _earliest_valid_start as _earliest_valid_start_fn
from soccer.schedule.timing import MatchTiming, effective_match_timing
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import MIN25, eligible_referee, scheduled_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.sweep


def _dt(h, m=0, s=0):
    return datetime.datetime(2026, 5, 1, h, m, s, tzinfo=datetime.UTC)


def _effective_match_timing(override_seconds, expected_seconds):
    match = MatchFactory(
        duration=None if override_seconds is None else datetime.timedelta(seconds=override_seconds)
    )
    timing = effective_match_timing(match)
    slot, period, half_time = (datetime.timedelta(seconds=x) for x in expected_seconds)
    assert timing == MatchTiming(slot, period, half_time)
    if slot >= datetime.timedelta(seconds=2):
        assert timing.play_duration + timing.half_time_duration <= timing.slot_duration


# Window 09:00-12:00, 25-minute match, 5-minute field break unless the row overrides.
def _earliest_valid_start():
    for window_start, field_busy, expected in [
        (_dt(9, 0, 13), [], _dt(9, 1)),  # rounds up to the whole minute
        (_dt(9, 40), [(_dt(10), _dt(10, 25))], _dt(10, 25)),  # the end hits the blocker
        (_dt(9, 30), [(_dt(10), _dt(10, 25))], _dt(9, 30)),  # fits before it
        (_dt(10, 29), [(_dt(10), _dt(10, 25))], _dt(10, 29)),  # after it
    ]:
        for busy in (field_busy, list(reversed(field_busy))):
            got = _earliest_valid_start_of(window_start, busy)
            assert got == expected, (window_start, busy)


def _earliest_valid_start_of(window_start, busy):
    return _earliest_valid_start_fn(
        window_start=window_start,
        window_end=_dt(12),
        duration=MIN25,
        field_occupancy_in_window=busy,
        team_occupancy_combined=[],
    )


def _inactive(ref, match):
    ref.active = False
    ref.save()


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


def _ref_eligible_for_slot_variant(stage, breakage, eligible):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    if breakage:
        breakage(ref, match)
    ref.refresh_from_db()
    state = _build_preload(stage)
    got = _ref_eligible_for_slot(ref, match, match.scheduled_start, MIN25, state)
    assert got is eligible


@pytest.mark.django_db
def test_scheduling_building_blocks(stage):
    """Timing and eligibility units; the cases needing rows are variants rolled back afterwards."""
    run_variants(
        [
            (
                _effective_match_timing,
                {"override_seconds": None, "expected_seconds": (2400, 600, 300)},
            ),
            (
                _effective_match_timing,
                {"override_seconds": 1020, "expected_seconds": (1020, 510, 0)},
            ),
            (
                _effective_match_timing,
                {"override_seconds": 1021, "expected_seconds": (1021, 510, 0)},
            ),
            (_effective_match_timing, {"override_seconds": 0, "expected_seconds": (0, 600, 300)}),
            (_effective_match_timing, {"override_seconds": 1, "expected_seconds": (1, 1, 0)}),
            _earliest_valid_start,
            *[
                (_ref_eligible_for_slot_variant, {"breakage": breakage, "eligible": False})
                for breakage in (
                    _inactive,
                    _no_league,
                    _no_availability,
                    _short_availability,
                    _home_conflict,
                    _away_conflict,
                    _double_booked,
                )
            ],
        ],
        stage=stage,
    )
