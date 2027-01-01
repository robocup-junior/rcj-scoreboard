"""Who may edit which roles.

Organizers edit every role, and create or delete them. Junior execs edit the description and
requirements of every role. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and requirements of that sport's existing
roles. Creating and deleting roles stays with organizers (:func:`core.people.service.may_edit_roles`).
"""

from collections.abc import Callable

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
    the committee of some sport."""
    return bool(committee_sports(snapshot))


def _role_editor(snapshot) -> Callable[[object], bool]:
    """The test of whether the holder of ``snapshot`` may change a role's requirements: every
    role for an organizer or a junior exec, else the roles of the
    sports whose committee they sit on. A role of no sport is the organizers' alone."""
    if snapshot.everything or snapshot.junior_exec:
        return lambda role: True
    sports = committee_sports(snapshot)
    return lambda role: role.decided_by_sport in sports


def may_edit_requirements(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s requirements (:func:`_role_editor`)."""
    return _role_editor(staff_snapshot(user, tournament))(role)


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description: those who change its requirements."""
    return may_edit_requirements(user, tournament, role)


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit (:func:`may_edit_role` for each)."""
    edits = _role_editor(staff_snapshot(user, tournament))
    return {role.pk for role in tournament.roles.select_related("league") if edits(role)}
