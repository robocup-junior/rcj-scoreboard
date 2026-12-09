"""Taking away a person's last referee role deletes their referee record
(``core.people.service._remove_referee``): the person's page asks first, the people grid refuses
and sends the user to the person's page. CSV imports and the other service callers do not ask."""

from django.core.exceptions import ValidationError

from core.people.models import RoleAssignment


def referee_loss(person, tokens, *, shown, scope=None) -> str | None:
    """What ``person`` loses when they are given exactly ``tokens`` (as
    :func:`core.people.service.assign_roles` reads them: only a referee role that was ``shown``
    and is in ``scope`` is taken away), as a sentence; None when their referee record stays."""
    from soccer.models import Referee

    referee = Referee.objects.filter(person=person).first()
    if referee is None:
        return None
    held = {
        str(pk)
        for pk in RoleAssignment.objects.filter(person=person, role__is_referee=True).values_list(
            "role_id", flat=True
        )
    }
    taken = held & set(shown) - set(tokens)
    if scope is not None:
        taken &= set(scope)
    if not held or held - taken:
        return None
    leagues = referee.league_eligibilities.count()
    conflicts = referee.conflicts.count()
    return (
        f"Taking away the referee role deletes {person.full_name}'s referee record: their "
        f"{leagues} referee league{'s' if leagues != 1 else ''}, {conflicts} team "
        f"conflict{'s' if conflicts != 1 else ''}, experience level, past tournaments, organizations "
        "and calendar feed link."
    )


def referee_loss_to_confirm(person, tokens, *, shown, scope=None) -> str | None:
    """:func:`referee_loss` for a page that asks first; None when the save refuses anyway (a
    referee with a match or a calendar-item seat keeps the role:
    :func:`core.people.service.check_referee_role_free`), so the refusal comes unhidden."""
    from core.people.service import check_referee_role_free

    loss = referee_loss(person, tokens, shown=shown, scope=scope)
    if loss is None:
        return None
    taken = person.assignments.filter(role__is_referee=True).select_related("role")
    try:
        check_referee_role_free(person, [assignment.role for assignment in taken])
    except ValidationError:
        return None
    return loss


def refuse_referee_loss(person, tokens, *, shown) -> None:
    """The people grid: no taking away the last referee role here (``ValidationError``). A
    referee with a match or a calendar-item seat gets that refusal first, as before."""
    from core.people.service import check_referee_role_free

    if loss := referee_loss(person, tokens, shown=shown):
        taken = person.assignments.filter(role__is_referee=True).select_related("role")
        check_referee_role_free(person, [assignment.role for assignment in taken])
        raise ValidationError(
            f"{loss} Do it on {person.full_name}'s page, which asks you to confirm."
        )


def _referee_roles(person):
    return [a.role for a in person.assignments.filter(role__is_referee=True).select_related("role")]


def referee_delete_refusal(person) -> str | None:
    """Why deleting ``person`` is refused: the refusal for taking away all their referee roles
    (a match or a calendar-item seat); None when it is not."""
    from core.people.service import check_referee_role_free

    try:
        check_referee_role_free(person, _referee_roles(person))
    except ValidationError as error:
        return error.messages[0]
    return None


def referee_delete_loss(person) -> str | None:
    """What deleting ``person`` takes with their referee record, as when its last role goes;
    None when there is none or the delete is refused anyway."""
    if referee_delete_refusal(person):
        return None
    return referee_loss(person, (), shown={str(role.pk) for role in _referee_roles(person)})
