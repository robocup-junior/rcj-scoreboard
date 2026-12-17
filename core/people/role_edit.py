"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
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
    """Whether the holder of ``snapshot`` may open the Roles page: an organizer, or the committee
    of some sport. The sidebar's People group links it on the same test."""
    return snapshot.everything or bool(committee_sports(snapshot))


def _role_editor(snapshot) -> Callable[[object], bool]:
    """The test of whether the holder of ``snapshot`` may edit a role: every role for an
    organizer (:func:`core.people.service.may_edit_roles`), else the roles of the sports whose
    committee they sit on. A role of no sport is the organizers' alone."""
    if snapshot.everything:
        return lambda role: True
    sports = committee_sports(snapshot)
    return lambda role: role.decided_by_sport in sports


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description and requirements."""
    return _role_editor(staff_snapshot(user, tournament))(role)


def may_edit_any_role(user, tournament) -> bool:
    """Whether ``user`` may open the roles page (:func:`opens_roles_page`)."""
    return opens_roles_page(staff_snapshot(user, tournament))


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit: all of them for an organizer, else those of the
    sports whose committee they sit on."""
    may_edit = _role_editor(staff_snapshot(user, tournament))
    return {role.pk for role in tournament.roles.select_related("league") if may_edit(role)}
