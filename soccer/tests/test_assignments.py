import datetime

import pytest
from django.utils import timezone

from soccer import assignments
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    StageFactory,
)


def _wire_match(tournament=None):
    """A scheduled match plus a referee in the same tournament."""
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    referee = RefereeFactory(tournament=tournament)
    return match, referee


@pytest.mark.django_db
def test_warnings_flags_missing_window_and_league():
    match, referee = _wire_match()
    # No availability window, no league eligibility, no conflicts.
    warnings = assignments.assignment_warnings(match, referee)
    assert any("availability window" in w for w in warnings)
    assert any("eligible" in w for w in warnings)


@pytest.mark.django_db
def test_warnings_empty_when_fully_eligible():
    match, referee = _wire_match()
    RefereeLeagueEligibilityFactory(referee=referee, league=match.stage.league)
    RefereeAvailabilityFactory(
        referee=referee,
        starts_at=match.scheduled_start - datetime.timedelta(hours=1),
        ends_at=match.scheduled_start + datetime.timedelta(hours=2),
    )
    assert assignments.assignment_warnings(match, referee) == []


@pytest.mark.django_db
def test_warnings_reports_team_conflict():
    match, referee = _wire_match()
    RefereeLeagueEligibilityFactory(referee=referee, league=match.stage.league)
    RefereeAvailabilityFactory(
        referee=referee,
        starts_at=match.scheduled_start - datetime.timedelta(hours=1),
        ends_at=match.scheduled_start + datetime.timedelta(hours=2),
    )
    RefereeTeamConflictFactory(referee=referee, team=match.home_team)
    warnings = assignments.assignment_warnings(match, referee)
    assert any("conflict with the home team" in w for w in warnings)


@pytest.mark.django_db
def test_warnings_reports_unscheduled_match():
    match, referee = _wire_match()
    match.scheduled_start = None
    match.save(update_fields=["scheduled_start"])
    warnings = assignments.assignment_warnings(match, referee)
    assert any("not scheduled" in w for w in warnings)
