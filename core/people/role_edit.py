"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and requirements of that sport's existing
roles. Junior execs (:func:`is_junior_exec`) edit only the description, of every role. Creating
and deleting roles stays with organizers (:func:`core.people.service.may_edit_roles`).
"""

from collections.abc import Callable

from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode
from core.roles import Cap, Sport
from core.scopes import staff_snapshot


def committee_sports(snapshot) -> set[str]:
    """The sports whose committee the holder of ``snapshot`` (``core.scopes.staff_snapshot``)
    sits on."""
    return {
        sport.value for sport in Sport if Cap.VOLUNTEERS_MANAGE in snapshot.caps(None, sport.value)
    }


def opens_roles_page(snapshot) -> bool:
    """Whether the holder of ``snapshot`` may open the Roles page by their seat: an organizer, or
    the committee of some sport. A junior exec opens it too (:func:`is_junior_exec`)."""
    return snapshot.everything or bool(committee_sports(snapshot))


def is_junior_exec(user, tournament) -> bool:
    """Whether ``user`` sits in a junior execs group of ``tournament`` (the tournament or its pk)
    while its approval mode is international. In regular mode the group grants nothing."""
    return (
        user.is_authenticated
        and ApprovalGroupMember.objects.filter(
            user=user,
            group__kind=ApprovalGroup.Kind.JUNIOR_EXECS,
            group__tournament=tournament,
            group__tournament__approval_mode=ApprovalMode.INTERNATIONAL,
        ).exists()
    )


def _role_editor(snapshot) -> Callable[[object], bool]:
    """The test of whether the holder of ``snapshot`` may change a role's requirements: every
    role for an organizer (:func:`core.people.service.may_edit_roles`), else the roles of the
    sports whose committee they sit on. A role of no sport is the organizers' alone."""
    if snapshot.everything:
        return lambda role: True
    sports = committee_sports(snapshot)
    return lambda role: role.decided_by_sport in sports


def may_edit_requirements(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s requirements (:func:`_role_editor`)."""
    return _role_editor(staff_snapshot(user, tournament))(role)


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description: those who change its requirements,
    and the junior execs."""
    return may_edit_requirements(user, tournament, role) or is_junior_exec(user, tournament)


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit (:func:`may_edit_role` for each): all of them for
    a junior exec, else those whose requirements they change."""
    roles = list(tournament.roles.select_related("league"))
    edits = _role_editor(staff_snapshot(user, tournament))
    ids = {role.pk for role in roles if edits(role)}
    if len(ids) < len(roles) and is_junior_exec(user, tournament):
        return {role.pk for role in roles}
    return ids
