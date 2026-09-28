"""Unit tests for the auto-placement building blocks in ``soccer.scheduling``."""

import datetime

import pytest

from core.tests.factories import StageFactory
from soccer import scheduling
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import MIN25, eligible_referee, scheduled_match


def _dt(h, m=0, s=0):
    return datetime.datetime(2026, 5, 1, h, m, s, tzinfo=datetime.UTC)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "match_minutes, template_minutes, expected",
    [(17, None, 17), (None, None, 25), (None, 30, 30), (17, 30, 17)],
)
def test_effective_match_duration(match_minutes, template_minutes, expected):
    match = MatchFactory(
        duration=datetime.timedelta(minutes=match_minutes) if match_minutes else None
    )
    if template_minutes:
        template = match.stage.league.tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=template_minutes)
        template.save()
        match.refresh_from_db()
    assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=expected)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "override_seconds, expected_seconds",
    [
        pytest.param(None, (1500, 600, 300), id="template-slot"),
        pytest.param(2400, (2400, 600, 300), id="longer-override-keeps-template-clock"),
        pytest.param(1500, (1500, 600, 300), id="override-exactly-fits"),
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
    timing = scheduling.effective_match_timing(match)
    slot, period, half_time = (datetime.timedelta(seconds=x) for x in expected_seconds)
    assert timing == scheduling.MatchTiming(slot, period, half_time)
    if slot >= datetime.timedelta(seconds=2):
        assert timing.play_duration + timing.half_time_duration <= timing.slot_duration


# Window 09:00-12:00, 25-minute match, 5-minute venue break unless the row overrides.
@pytest.mark.parametrize(
    "window, venue_busy, team_busy, expected",
    [
        pytest.param(None, [], [], _dt(9), id="empty-window"),
        pytest.param((_dt(9), _dt(9, 20)), [], [], None, id="window-too-short"),
        pytest.param(None, [(_dt(9), _dt(9, 25))], [], _dt(9, 30), id="venue-blocker-plus-break"),
        pytest.param(None, [], [(_dt(9), _dt(9, 25))], _dt(9, 25), id="team-blocker-no-break"),
        pytest.param(
            None, [(_dt(9), _dt(9, 25))], [(_dt(9, 30), _dt(10))], _dt(10), id="both-blockers"
        ),
        pytest.param((_dt(9), _dt(9, 50)), [(_dt(9), _dt(9, 25))], [], None, id="tail-too-short"),
        pytest.param(None, [(_dt(9, 10), _dt(9, 35))], [], _dt(9, 40), id="later-block-plus-break"),
        pytest.param(
            None,
            [(_dt(9), _dt(9, 25)), (_dt(9, 30), _dt(9, 55))],
            [],
            _dt(10),
            id="chained-blockers",
        ),
        pytest.param((_dt(9, 0, 13), _dt(12)), [], [], _dt(9, 1), id="rounds-up-to-whole-minute"),
        pytest.param(
            (_dt(9, 40), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(10, 30), id="end-hits-blocker"
        ),
        pytest.param(
            (_dt(9, 30), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(9, 30), id="fits-before"
        ),
        pytest.param(
            (_dt(10, 29), _dt(12)), [(_dt(10), _dt(10, 25))], [], _dt(10, 30), id="one-minute-early"
        ),
    ],
)
def test_earliest_valid_start(window, venue_busy, team_busy, expected):
    window_start, window_end = window or (_dt(9), _dt(12))
    for busy in (venue_busy, list(reversed(venue_busy))):
        got = scheduling._earliest_valid_start(
            window_start=window_start,
            window_end=window_end,
            duration=MIN25,
            venue_occupancy_in_window=busy,
            team_occupancy_combined=team_busy,
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == expected


def _inactive(ref, match):
    ref.active = False
    ref.save()


def _no_league(ref, match):
    ref.league_eligibilities.all().delete()


def _no_availability(ref, match):
    ref.availability.all().delete()


def _short_availability(ref, match):
    ref.availability.update(ends_at=match.scheduled_start + datetime.timedelta(minutes=10))


def _home_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)


def _away_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)


def _unrelated_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref)


def _double_booked(ref, match):
    other = scheduled_match(StageFactory(league=match.stage.league))
    MatchRefereeFactory(match=other, referee=ref)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "breakage, eligible",
    [
        (None, True),
        (_inactive, False),
        (_no_league, False),
        (_no_availability, False),
        (_short_availability, False),
        (_home_conflict, False),
        (_away_conflict, False),
        (_unrelated_conflict, True),
        (_double_booked, False),
    ],
)
def test_ref_eligible_for_slot(stage, breakage, eligible):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    if breakage:
        breakage(ref, match)
    ref.refresh_from_db()
    state = scheduling._build_preload(stage)
    got = scheduling._ref_eligible_for_slot(ref, match, match.scheduled_start, MIN25, state)
    assert got is eligible
