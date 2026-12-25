"""Soccer conflict details go only to this tournament's active Soccer managers."""

import pytest

from core.models import PendingToast
from core.people.managers import managers
from core.roles import Cap, Sport
from core.scopes import staff_snapshot
from core.tests.factories import (
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    add_staff,
)
from soccer.models import RefereeTeamConflict
from soccer.referees import assignments
from soccer.referees.conflict_alerts import notify_new_conflicts
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match
from tests.helpers import give_permission, permission_assignments

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _recipients_follow_soccer_management_permission(tournament, roles, active, expected):
    user = UserFactory(is_active=active)
    for role in roles:
        give_permission(user, tournament, role)
    permitted = Cap.REFEREES_MANAGE in staff_snapshot(user, tournament).caps(sport=Sport.SOCCER)
    assert permitted == expected
    assert (user in managers(tournament, Cap.REFEREES_MANAGE, Sport.SOCCER)) == expected


def _real_conflict_toast_excludes_rescue_only_and_foreign_managers(stage):
    tournament = stage.league.tournament
    host = TournamentMembershipFactory(tournament=tournament).user
    soccer = add_staff(tournament, "soccer.committee")
    rescue = add_staff(tournament, "rescue.committee")
    foreign = add_staff(TournamentFactory(), "soccer.committee")
    inactive_host = TournamentMembershipFactory(tournament=tournament).user
    inactive_host.is_active = False
    inactive_host.save(update_fields=["is_active"])
    match = scheduled_match(stage)
    referee = eligible_referee(stage.league)
    assignments.assign_referee(match, referee)
    toasts = PendingToast.objects.filter(text__startswith="Referee conflict:")
    notify_new_conflicts(tournament)
    assert not toasts.exists()
    RefereeTeamConflict.objects.create(referee=referee, team=match.home_team)

    notify_new_conflicts(tournament)
    assert toasts.count() == 2
    assert set(toasts.values_list("recipient_id", flat=True)) == {host.pk, soccer.pk}
    assert not toasts.filter(recipient__in=[rescue, foreign, inactive_host]).exists()
    assert all(match.home_team.name in toast.text and match.code in toast.text for toast in toasts)
    notify_new_conflicts(tournament)
    assert toasts.count() == 2
    permission_assignments(tournament, soccer).delete()
    assert soccer not in managers(tournament, Cap.REFEREES_MANAGE, Sport.SOCCER)


def test_conflict_alert_recipient_scope(tournament, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (
                _recipients_follow_soccer_management_permission,
                {"roles": ["rescue.committee"], "active": True, "expected": False},
            ),
            (
                _recipients_follow_soccer_management_permission,
                {"roles": ["soccer.committee"], "active": True, "expected": True},
            ),
            (
                _recipients_follow_soccer_management_permission,
                {
                    "roles": ["rescue.committee", "soccer.committee"],
                    "active": True,
                    "expected": True,
                },
            ),
            (
                _recipients_follow_soccer_management_permission,
                {"roles": ["soccer.inspector"], "active": True, "expected": False},
            ),
            (
                _recipients_follow_soccer_management_permission,
                {"roles": ["soccer.committee"], "active": False, "expected": False},
            ),
            _real_conflict_toast_excludes_rescue_only_and_foreign_managers,
        ],
        tournament=tournament,
        stage=stage,
    )
