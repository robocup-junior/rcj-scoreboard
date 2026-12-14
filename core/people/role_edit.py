"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and requirements of that sport's existing
roles. Creating and deleting roles stays with organizers (:func:`core.people.service.may_edit_roles`).
"""

from core.people.service import may_edit_roles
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


def _committee_sports(user, tournament) -> set[str]:
    """The sports whose committee ``user`` sits on in ``tournament``."""
    return committee_sports(staff_snapshot(user, tournament))


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description and requirements."""
    if may_edit_roles(user, tournament):
        return True
    sport = role.decided_by_sport
    return bool(sport) and sport in _committee_sports(user, tournament)


def may_edit_any_role(user, tournament) -> bool:
    """Whether ``user`` may open the roles page (:func:`opens_roles_page`)."""
    return opens_roles_page(staff_snapshot(user, tournament))


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit: all of them for an organizer, else those of the
    sports whose committee they sit on."""
    roles = list(tournament.roles.select_related("league"))
    if may_edit_roles(user, tournament):
        return {role.pk for role in roles}
    sports = _committee_sports(user, tournament)
    return {role.pk for role in roles if role.decided_by_sport in sports}
