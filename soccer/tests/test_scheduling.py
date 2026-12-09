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


def _dt(h, m=0, s=0):
    return datetime.datetime(2026, 5, 1, h, m, s, tzinfo=datetime.UTC)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "override_seconds, expected_seconds",
    [
        pytest.param(None, (2400, 600, 300), id="template-slot"),
        pytest.param(1020, (1020, 510, 0), id="shorter-override-halves-the-slot"),
        pytest.param(1021, (1021, 510, 0), id="odd-second-slot-uses-whole-second-periods"),
        pytest.param(0, (0, 600, 300), id="zero-override-keeps-template-clock"),
        pytest.param(1, (1, 1, 0), id="sub-two-second-slot-keeps-a-positive-period"),
    ],
)
def test_effective_match_timing(override_seconds, expected_seconds):
    match = MatchFactory(
        duration=None if override_seconds is None else datetime.timedelta(seconds=override_seconds)
    )
    timing = effective_match_timing(match)
    slot, period, half_time = (datetime.timedelta(seconds=x) for x in expected_seconds)
    assert timing == MatchTiming(slot, period, half_time)
    if slot >= datetime.timedelta(seconds=2):
        assert timing.play_duration + timing.half_time_duration <= timing.slot_duration


# Window 09:00-12:00, 25-minute match, 5-minute field break unless the row overrides.
@pytest.mark.parametrize(
    "window, field_busy, team_busy, expected",
    [
        pytest.param((_dt(9, 0, 13), _dt(12)), [], [], _dt(9, 1), id="rounds-up-to-whole-minute"),
        pytest.param(
            (_dt(9, 40), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(10, 25), id="end-hits-blocker"
        ),
        pytest.param(
            (_dt(9, 30), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(9, 30), id="fits-before"
        ),
        pytest.param(
            (_dt(10, 29), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(10, 29), id="after-blocker"
        ),
    ],
)
def test_earliest_valid_start(window, field_busy, team_busy, expected):
    window_start, window_end = window or (_dt(9), _dt(12))
    for busy in (field_busy, list(reversed(field_busy))):
        got = _earliest_valid_start(
            window_start=window_start,
            window_end=window_end,
            duration=MIN25,
            field_occupancy_in_window=busy,
            team_occupancy_combined=team_busy,
        )
        assert got == expected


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


@pytest.mark.django_db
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
def test_ref_eligible_for_slot(stage, breakage, eligible):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    if breakage:
        breakage(ref, match)
    ref.refresh_from_db()
    state = _build_preload(stage)
    got = _ref_eligible_for_slot(ref, match, match.scheduled_start, MIN25, state)
    assert got is eligible
