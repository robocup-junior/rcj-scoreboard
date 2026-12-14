"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and requirements of that sport's existing
roles. Junior execs (:func:`is_junior_exec`) edit only the description, of every role. Creating
and deleting roles stays with organizers (:func:`core.people.service.may_edit_roles`).
"""

from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode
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
    """Whether the holder of ``snapshot`` may open the Roles page by their seat: an organizer, or
    the committee of some sport. A junior exec opens it too (:func:`may_edit_any_role`)."""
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


def _committee_sports(user, tournament) -> set[str]:
    """The sports whose committee ``user`` sits on in ``tournament``."""
    return committee_sports(staff_snapshot(user, tournament))


def may_edit_requirements(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s requirements: an organizer, or the committee of
    its sport."""
    if may_edit_roles(user, tournament):
        return True
    sport = role.decided_by_sport
    return bool(sport) and sport in _committee_sports(user, tournament)


def may_edit_role(user, tournament, role) -> bool:
    """Whether ``user`` may change ``role``'s description: those who change its requirements,
    and the junior execs."""
    return may_edit_requirements(user, tournament, role) or is_junior_exec(user, tournament)


def may_edit_any_role(user, tournament) -> bool:
    """Whether ``user`` may open the roles page (:func:`opens_roles_page`, or a junior exec)."""
    return opens_roles_page(staff_snapshot(user, tournament)) or is_junior_exec(user, tournament)


def editable_role_ids(user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit: all of them for an organizer or a junior exec,
    else those of the sports whose committee they sit on."""
    roles = list(tournament.roles.select_related("league"))
    if may_edit_roles(user, tournament) or is_junior_exec(user, tournament):
        return {role.pk for role in roles}
    sports = _committee_sports(user, tournament)
    return {role.pk for role in roles if role.decided_by_sport in sports}
