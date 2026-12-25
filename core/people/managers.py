"""Whom to tell when a tournament's organizers have something to do."""

from django.db.models import Q

from core.models import TournamentMembership, User
from core.people.service import held_permissions
from core.roles import ROLES


def managers(tournament, cap=None, *sports):
    """The tournament's active hosts and, with ``cap``, the active holders of a role of
    ``sports`` that has it. ``Cap.VOLUNTEERS_MANAGE`` finds the committees."""
    hosts = tournament.memberships.filter(role=TournamentMembership.Role.HOST)
    found = Q(pk__in=hosts.values("user_id"))
    if cap is not None:
        roles = [key for key, role in ROLES.items() if role.sport in sports and cap in role.caps]
        holders = held_permissions(person__tournament=tournament, role__permission__in=roles)
        found |= Q(pk__in=holders.values("person__user_id"))
    return User.objects.filter(found, is_active=True)
