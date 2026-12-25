"""Soccer conflict details go only to this tournament's active Soccer managers."""

import pytest

from core.models import PendingToast
from core.people.managers import managers
from core.roles import Cap, Sport
from core.scopes import staff_snapshot
from core.tests.factories import (
    TournamentFactory,
    UserFactory,
)
from soccer.models import RefereeTeamConflict
from soccer.referees import assignments
from soccer.referees.conflict_alerts import notify_new_conflicts
from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match
from tests.facets import scenario
from tests.helpers import give_permission, make_caller, permission_assignments

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.mark.parametrize(
    "roles, active, expected",
    [
        (["rescue.committee"], True, False),
        (["soccer.committee"], True, True),
        (["rescue.committee", "soccer.committee"], True, True),
        (["soccer.inspector"], True, False),
        (["soccer.committee"], False, False),
    ],
)
def facet_recipients_follow_soccer_management_permission(tournament, roles, active, expected):
    user = UserFactory(is_active=active)
    for role in roles:
        give_permission(user, tournament, role)
    permitted = Cap.REFEREES_MANAGE in staff_snapshot(user, tournament).caps(sport=Sport.SOCCER)
    assert permitted == expected
    assert (user in managers(tournament, Cap.REFEREES_MANAGE, Sport.SOCCER)) == expected


def facet_real_conflict_toast_excludes_rescue_only_and_foreign_managers(stage):
    tournament = stage.league.tournament
    host = make_caller("host", tournament)
    soccer = make_caller("soccer.committee", tournament)
    rescue = make_caller("rescue.committee", tournament)
    foreign = make_caller("soccer.committee", TournamentFactory())
    inactive_host = make_caller("inactive_host", tournament)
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


test_conflict_alert_recipient_scope = scenario("stage")
