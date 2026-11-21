"""Capabilities come from the roles assigned to a person: a role's ``permission`` is the fixed
permission set its approved holders get."""

import pytest

from core.roles import Cap
from core.scopes import staff_snapshot
from core.tests.factories import (
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _holder(tournament, *, status="approved", permission="soccer.scorekeeper"):
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, email=user.email, status=status)
    role = RoleFactory(tournament=tournament, sport="soccer", name="Scorer", permission=permission)
    RoleAssignmentFactory(person=person, role=role)
    return user


def test_assigned_role_with_permission_gives_its_caps():
    tournament = TournamentFactory()
    user = _holder(tournament)
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


def test_give_permission_gives_its_caps():
    tournament = TournamentFactory()
    user = UserFactory()
    give_permission(user, tournament, "soccer.scorekeeper")
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


def test_role_without_permission_gives_no_caps():
    tournament = TournamentFactory()
    user = _holder(tournament, permission="")
    snapshot = staff_snapshot(user, tournament)
    assert not snapshot.caps()
    assert not snapshot.has_role


def test_applied_person_gets_no_caps():
    tournament = TournamentFactory()
    user = _holder(tournament, status="applied")
    assert not staff_snapshot(user, tournament).caps()


def test_declined_person_gets_no_caps():
    tournament = TournamentFactory()
    user = _holder(tournament, status="declined")
    assert not staff_snapshot(user, tournament).caps()


def test_person_in_other_tournament_gives_nothing():
    tournament, other = TournamentFactory(), TournamentFactory()
    user = _holder(other)
    assert not staff_snapshot(user, tournament).caps()
    assert Cap.RESULTS_ENTER in staff_snapshot(user, other).caps(sport="soccer")


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_giving_a_permission_approves_an_applied_or_declined_person(status):
    tournament, by = TournamentFactory(), UserFactory()
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, email=user.email, status=status)
    give_permission(user, tournament, "soccer.scorekeeper", by=by)
    person.refresh_from_db()
    assert (person.status, person.decided_by) == ("approved", by)
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


def _reviewer(tournament):
    from core.tests.factories import LeagueFactory

    LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    user = UserFactory()
    return user, give_permission(user, tournament, "rescue.reviewer")


@pytest.mark.parametrize("deleted", ["assignment", "person", "role"])
def test_deleting_a_reviewer_assignment_removes_the_reviewer_rows(deleted):
    from documents.models import Reviewer

    tournament = TournamentFactory()
    user, assignment = _reviewer(tournament)
    assert Reviewer.objects.filter(user=user).exists()
    {"assignment": assignment, "person": assignment.person, "role": assignment.role}[
        deleted
    ].delete()
    assert not Reviewer.objects.filter(user=user).exists()
    assert not staff_snapshot(user, tournament).caps()


def test_a_permission_role_is_not_a_custom_role_on_the_setup_pages(client):
    """It is renamed on its own row of the Roles page, and never deleted there."""
    from django.urls import reverse

    from core.tests.factories import TournamentMembershipFactory

    tournament = TournamentFactory()
    _user, assignment = _reviewer(tournament)
    client.force_login(TournamentMembershipFactory(tournament=tournament, role="host").user)
    setup = client.get(reverse("tournament:roles", kwargs={"slug": tournament.slug}))
    assert assignment.role not in setup.context["volunteer_roles"]
    url = reverse(
        "tournament:role_delete", kwargs={"slug": tournament.slug, "pk": assignment.role.pk}
    )
    assert client.get(url).status_code == 404
    assert client.post(url, {}).status_code == 404
