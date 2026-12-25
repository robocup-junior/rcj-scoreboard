"""D-V1-14: a referee conflict that stands after a change is a to-do, a toast and a notice."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast
from core.notifications.passes import plan_due
from core.people.managers import managers
from core.roles import Cap, Sport
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.models import RefereeTeamConflict
from soccer.referees import assignments
from soccer.referees.conflict_alerts import (
    NOTICE,
    notify_new_conflicts,
    open_conflicts,
    referee_notices,
)
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def match(stage):
    return scheduled_match(stage)


def _conflicted(match, **kwargs):
    """An assigned referee, then a conflict recorded behind the assignment's back."""
    ref = eligible_referee(match.stage.league, **kwargs)
    assignments.assign_referee(match, ref)
    RefereeTeamConflict.objects.create(referee=ref, team=match.home_team)
    return ref


def _todo(match):
    league = match.stage.league
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return [i for i in league_todo(league, ctx=ctx) if i.step == "referee_conflict"]


def _a_conflict_created_by_a_change_is_open_and_a_to_do(match):
    ref = _conflicted(match)
    [conflict] = open_conflicts(match.stage.league.tournament)
    assert conflict.referee == ref and conflict.match == match
    [item] = _todo(match)
    assert match.code in item.title and item.required and not item.done


def _a_confirmed_conflict_is_not_new(match):
    ref = eligible_referee(match.stage.league)
    RefereeTeamConflict.objects.create(referee=ref, team=match.home_team)
    assignments.assign_referee(match, ref, confirm_conflict=True)
    assert open_conflicts(match.stage.league.tournament) == []
    assert _todo(match) == []


def _a_conflicted_referee_who_opened_the_match_in_the_app_is_an_open_conflict(match):
    # D-W-3: added by themselves, flagged, never confirmed by a host: to-do, toast and notice.
    ref = eligible_referee(match.stage.league, person__user=UserFactory())
    RefereeTeamConflict.objects.create(referee=ref, team=match.home_team)
    row = assignments.ensure_user_assigned(match, ref.person.user)
    assert row is not None
    [conflict] = open_conflicts(match.stage.league.tournament)
    assert conflict.referee == ref
    [item] = _todo(match)
    assert match.code in item.title and item.required
    assert referee_notices(ref) == [NOTICE.format(code=match.code)]


def _swapping_the_referee_clears_the_to_do(match):
    _conflicted(match)
    row = match.match_referees.get()
    assignments.remove_referee(match, row.pk)
    assert _todo(match) == []


def _referee_managers_are_hosts_and_roles_that_assign(match):
    tournament = match.stage.league.tournament
    host = TournamentMembershipFactory(tournament=tournament).user
    committee = UserFactory()
    give_permission(committee, tournament, "soccer.committee")
    scorer = UserFactory()
    give_permission(scorer, tournament, "soccer.inspector")
    found = set(managers(tournament, Cap.REFEREES_MANAGE, Sport.SOCCER))
    assert host in found and committee in found and scorer not in found


def _managers_are_toasted_once_per_conflict(match):
    tournament = match.stage.league.tournament
    host = TournamentMembershipFactory(tournament=tournament).user
    _conflicted(match)
    plan_due(timezone.now(), dry_run=True)
    assert not PendingToast.objects.exists()
    plan_due(timezone.now())
    toast = PendingToast.objects.get(recipient=host)
    assert match.code in toast.text and toast.level == PendingToast.Level.WARNING
    notify_new_conflicts(tournament)
    assert PendingToast.objects.filter(recipient=host).count() == 1


def _the_referee_sees_the_notice_on_their_own_matches(match, client):
    user = UserFactory()
    ref = _conflicted(match, person__user=user)
    assert referee_notices(ref) == [NOTICE.format(code=match.code)]
    client.force_login(user)
    resp = client.get(
        reverse("tournament:my_matches", kwargs={"slug": match.stage.league.tournament.slug})
    )
    assert (
        f"A conflict was detected for match {match.code}. Please contact" in resp.content.decode()
    )
    assert "swap with someone who has no conflict" in resp.content.decode()


def _no_conflict_no_notice(match, client):
    user = UserFactory()
    ref = eligible_referee(match.stage.league, person__user=user)
    assignments.assign_referee(match, ref)
    assert referee_notices(ref) == []


def test_conflict_alerts(client, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            Group(
                "match",
                [
                    _a_conflict_created_by_a_change_is_open_and_a_to_do,
                    _a_confirmed_conflict_is_not_new,
                    _a_conflicted_referee_who_opened_the_match_in_the_app_is_an_open_conflict,
                    _swapping_the_referee_clears_the_to_do,
                    _referee_managers_are_hosts_and_roles_that_assign,
                    _managers_are_toasted_once_per_conflict,
                    _the_referee_sees_the_notice_on_their_own_matches,
                    _no_conflict_no_notice,
                ],
            ),
        ],
        client=client,
        stage=stage,
        lazy={"match": match},
    )
