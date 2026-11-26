"""Soccer conflict details go only to this tournament's active Soccer managers."""

import pytest

from core.models import PendingToast, StaffGrant
from core.roles import Cap, Sport
from core.scopes import staff_snapshot
from core.tests.factories import StaffGrantFactory, TournamentMembershipFactory, UserFactory
from soccer.models import RefereeTeamConflict
from soccer.referees import assignments
from soccer.referees.conflict_alerts import notify_new_conflicts, referee_managers
from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "roles,active,expected",
    [
        (["rescue.committee"], True, False),
        (["soccer.committee"], True, True),
        (["rescue.committee", "soccer.committee"], True, True),
        (["soccer.scorekeeper"], True, False),
        (["soccer.committee"], False, False),
    ],
)
def test_recipients_follow_soccer_management_permission(tournament, roles, active, expected):
    user = UserFactory(is_active=active)
    for role in roles:
        StaffGrantFactory(tournament=tournament, user=user, role=role)
    permitted = Cap.REFEREES_MANAGE in staff_snapshot(user, tournament).caps(sport=Sport.SOCCER)
    assert permitted == expected
    assert (user in referee_managers(tournament)) == expected


def test_real_conflict_toast_excludes_rescue_only_and_foreign_managers(stage):
    tournament = stage.league.tournament
    host = TournamentMembershipFactory(tournament=tournament).user
    soccer = StaffGrantFactory(tournament=tournament, role="soccer.committee").user
    rescue = StaffGrantFactory(tournament=tournament, role="rescue.committee").user
    foreign = StaffGrantFactory(role="soccer.committee").user
    inactive_host = TournamentMembershipFactory(tournament=tournament).user
    inactive_host.is_active = False
    inactive_host.save(update_fields=["is_active"])
    match = scheduled_match(stage)
    referee = eligible_referee(stage.league)
    assignments.assign_referee(match, referee)
    assert notify_new_conflicts(tournament) == 0
    RefereeTeamConflict.objects.create(referee=referee, team=match.home_team)

    assert notify_new_conflicts(tournament) == 2

    toasts = PendingToast.objects.filter(text__startswith="Referee conflict:")
    assert set(toasts.values_list("recipient_id", flat=True)) == {host.pk, soccer.pk}
    assert not toasts.filter(recipient__in=[rescue, foreign, inactive_host]).exists()
    assert all(match.home_team.name in toast.text and match.code in toast.text for toast in toasts)
    assert notify_new_conflicts(tournament) == 0
    StaffGrant.objects.filter(tournament=tournament, user=soccer).delete()
    assert soccer not in referee_managers(tournament)
