"""The approval sides a decider holds for one application (issue #686, shape 1).

Organizers act for the local side; the league organizers and committees of the applicant's
sports for the international side; members of an approval group for their group's side, on any
application. A volunteer who only peers may approve a Waiting application and holds no side.
"""

from core.people.applications import _committee_decides
from core.people.approval_models import ApprovalGroupMember, Side
from core.roles import Cap


def group_sides(user, tournament) -> set[str]:
    """The sides of the approval groups ``user`` belongs to in ``tournament``."""
    if not user.is_authenticated:
        return set()
    return set(
        ApprovalGroupMember.objects.filter(group__tournament=tournament, user=user).values_list(
            "group__side", flat=True
        )
    )


def approver_sides(user, tournament, staff, applicant) -> frozenset[str]:
    """The side values (``Side``) ``user`` may decide ``applicant`` for."""
    sides = set(group_sides(user, tournament))
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        sides.add(Side.LOCAL.value)
    if _committee_decides(staff, applicant):
        sides.add(Side.INTERNATIONAL.value)
    return frozenset(sides)
