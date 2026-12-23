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

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


_roles = iter(range(1, 1000))


def _holder(tournament, *, status="approved", permission="soccer.committee"):
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, email=user.email, status=status)
    role = RoleFactory(
        tournament=tournament, sport="soccer", name=f"Scorer {next(_roles)}", permission=permission
    )
    RoleAssignmentFactory(person=person, role=role)
    return user


def test_caps_come_from_approved_holders_of_a_role_with_a_permission():
    tournament, other = TournamentFactory(), TournamentFactory()
    user = _holder(tournament)
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")
    # Giving a permission gives its caps.
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")
    # A role without a permission gives none.
    snapshot = staff_snapshot(_holder(tournament, permission=""), tournament)
    assert not snapshot.caps()
    assert not snapshot.has_role
    # An applied or declined holder gets none.
    for status in ("applied", "declined"):
        assert not staff_snapshot(_holder(tournament, status=status), tournament).caps(), status
    # A person in another tournament gives nothing here.
    user = _holder(other)
    assert not staff_snapshot(user, tournament).caps()
    assert Cap.RESULTS_ENTER in staff_snapshot(user, other).caps(sport="soccer")
    # Giving a permission approves an applied or declined person.
    by = UserFactory()
    for status in ("applied", "declined"):
        user = UserFactory()
        person = PersonFactory(tournament=tournament, user=user, email=user.email, status=status)
        give_permission(user, tournament, "soccer.committee", by=by)
        person.refresh_from_db()
        assert (person.status, person.decided_by) == ("approved", by)
        assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


def _reviewer(tournament):
    from core.tests.factories import LeagueFactory

    LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    user = UserFactory()
    return user, give_permission(user, tournament, "rescue.reviewer")


def test_deleting_a_reviewer_assignment_removes_the_reviewer_rows():
    from documents.models import Reviewer

    for deleted in ("assignment", "person", "role"):
        tournament = TournamentFactory()
        user, assignment = _reviewer(tournament)
        assert Reviewer.objects.filter(user=user).exists()
        {"assignment": assignment, "person": assignment.person, "role": assignment.role}[
            deleted
        ].delete()
        assert not Reviewer.objects.filter(user=user).exists(), deleted
        assert not staff_snapshot(user, tournament).caps(), deleted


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
