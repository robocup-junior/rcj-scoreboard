import datetime

import pytest
from django.utils import timezone

from soccer import assignments
from soccer.models import MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    StageFactory,
    TournamentFactory,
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


@pytest.mark.django_db
def test_assign_referee_succeeds_without_any_window():
    """The core requirement: a window-less referee can still be assigned."""
    match, referee = _wire_match()
    mr = assignments.assign_referee(match, referee, role="main")
    assert mr.pk is not None
    assert mr.role == "main"
    assert MatchReferee.objects.filter(match=match, referee=referee).count() == 1


@pytest.mark.django_db
def test_assign_referee_rejects_inactive():
    match, referee = _wire_match()
    referee.active = False
    referee.save(update_fields=["active"])
    with pytest.raises(assignments.AssignmentError, match="active"):
        assignments.assign_referee(match, referee)


@pytest.mark.django_db
def test_assign_referee_rejects_cross_tournament():
    match, _ = _wire_match()
    other = RefereeFactory(tournament=TournamentFactory())
    with pytest.raises(assignments.AssignmentError, match="different tournament"):
        assignments.assign_referee(match, other)


@pytest.mark.django_db
def test_assign_referee_rejects_duplicate():
    match, referee = _wire_match()
    assignments.assign_referee(match, referee)
    with pytest.raises(assignments.AssignmentError, match="already assigned"):
        assignments.assign_referee(match, referee)


@pytest.mark.django_db
def test_assign_referee_rejects_unknown_role():
    match, referee = _wire_match()
    with pytest.raises(assignments.AssignmentError, match="role"):
        assignments.assign_referee(match, referee, role="umpire")


@pytest.mark.django_db
def test_assign_referee_rejects_bye():
    match, referee = _wire_match()
    match.is_bye = True  # in-memory: the guard reads the attribute and raises before any write
    with pytest.raises(assignments.AssignmentError, match="bye"):
        assignments.assign_referee(match, referee)


@pytest.mark.django_db
def test_assignable_excludes_inactive_and_already_assigned():
    match, referee = _wire_match()
    tournament = match.stage.league.tournament
    other = RefereeFactory(tournament=tournament)
    inactive = RefereeFactory(tournament=tournament, active=False)
    assignments.assign_referee(match, referee)  # now assigned
    ids = set(assignments.assignable_referees(match).values_list("pk", flat=True))
    assert other.pk in ids
    assert referee.pk not in ids  # already assigned
    assert inactive.pk not in ids  # inactive


@pytest.mark.django_db
def test_remove_referee_deletes_row():
    match, referee = _wire_match()
    mr = assignments.assign_referee(match, referee)
    assert assignments.remove_referee(match, mr.pk) is True
    assert MatchReferee.objects.filter(pk=mr.pk).count() == 0
    assert assignments.remove_referee(match, mr.pk) is False  # already gone
