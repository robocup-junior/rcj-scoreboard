"""Who may edit which roles.

Organizers edit every role, and create or delete them. The committee of a sport (holders of
``Cap.VOLUNTEERS_MANAGE`` there) edits only the description and requirements of that sport's existing
roles. Junior execs (:func:`is_junior_exec`) edit only the description, of every role.

``staff`` is the caller's ``core.scopes.StaffSnapshot``, which a view already holds.
"""

from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode


def opens_roles_page(staff) -> bool:
    """Whether the holder of ``staff`` may open the Roles page by their seat: an organizer, or
    the committee of some sport. A junior exec opens it too (:func:`is_junior_exec`)."""
    return staff.everything or bool(staff.managed_sports)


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


def may_edit_requirements(staff, role) -> bool:
    """Whether the holder of ``staff`` may change ``role``'s requirements: every role for an
    organizer, else the roles of the sports whose committee they sit on. A role of no sport is
    the organizers' alone."""
    return staff.everything or role.decided_by_sport in staff.managed_sports


def may_edit_role(staff, user, role) -> bool:
    """Whether ``user``, the holder of ``staff``, may change ``role``'s description: those who
    change its requirements, and the junior execs."""
    return may_edit_requirements(staff, role) or is_junior_exec(user, role.tournament_id)


def editable_role_ids(staff, user, tournament) -> set[int]:
    """The ids of the roles ``user`` may edit (:func:`may_edit_role` for each)."""
    roles = list(tournament.roles.select_related("league"))
    ids = {role.pk for role in roles if may_edit_requirements(staff, role)}
    if len(ids) < len(roles) and is_junior_exec(user, tournament):
        return {role.pk for role in roles}
    return ids
