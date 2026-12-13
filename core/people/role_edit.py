"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and rules of that sport's existing
roles. Creating and deleting roles stays with organizers (:func:`core.people.service.may_edit_roles`).
"""

from core.people.service import may_edit_roles
from core.roles import Cap, Sport
from core.scopes import staff_snapshot


def _committee_sports(user, tournament) -> set[str]:
    """The sports whose committee ``user`` sits on in ``tournament``."""
    snapshot = staff_snapshot(user, tournament)
    return {
        sport.value for sport in Sport if Cap.VOLUNTEERS_MANAGE in snapshot.caps(None, sport.value)
    }


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description and rules."""
    if may_edit_roles(user, tournament):
        return True
    sport = role.decided_by_sport
    return bool(sport) and sport in _committee_sports(user, tournament)


def may_edit_any_role(user, tournament) -> bool:
    """Whether ``user`` may open the roles page: an organizer, or a committee of some sport."""
    return may_edit_roles(user, tournament) or bool(_committee_sports(user, tournament))


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit: all of them for an organizer, else those of the
    sports whose committee they sit on."""
    roles = list(tournament.roles.select_related("league"))
    if may_edit_roles(user, tournament):
        return {role.pk for role in roles}
    sports = _committee_sports(user, tournament)
    return {role.pk for role in roles if role.decided_by_sport in sports}
