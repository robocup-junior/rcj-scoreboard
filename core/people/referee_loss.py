"""Taking away a person's last referee role, or deleting the person, deletes their referee record
(``core.people.service._remove_referee``, ``PersonDeleteView``). A referee with a match or a
calendar-item seat keeps the record: :func:`check_referee_free` refuses both, naming the action.
Without any, the person's page and the delete page ask first, naming what goes with it
(:func:`referee_loss`, :func:`referee_delete_loss`); the people grid refuses and sends the user
to the person's page. CSV imports and the other service callers do not ask."""

from django.core.exceptions import ValidationError

from core.people.models import RoleAssignment


def referee_loss(person, tokens, *, shown, scope=None) -> str | None:
    """What ``person`` loses when they are given exactly ``tokens`` (as
    :func:`core.people.role_tokens.assign_roles` reads them: only a referee role that was ``shown``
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
    return _loss_sentence(person, referee, "Taking away the referee role deletes")


def _loss_sentence(person, referee, action) -> str:
    leagues = referee.league_eligibilities.count()
    conflicts = referee.conflicts.count()
    return (
        f"{action} {person.full_name}'s referee record: their "
        f"{leagues} referee league{'s' if leagues != 1 else ''}, {conflicts} team "
        f"conflict{'s' if conflicts != 1 else ''}, experience level, past tournaments, organizations "
        "and calendar feed link."
    )


def _check_referee_roles_free(person) -> None:
    """``ValidationError`` when a match or calendar-item seat keeps ``person``'s referee roles."""
    from core.people.service import check_referee_role_free

    taken = person.assignments.filter(role__is_referee=True).select_related("role")
    check_referee_role_free(person, [assignment.role for assignment in taken])


def referee_loss_to_confirm(person, tokens, *, shown, scope=None) -> str | None:
    """:func:`referee_loss` for a page that asks first; None when the save refuses anyway (a
    referee with a match or a calendar-item seat keeps the role:
    :func:`core.people.service.check_referee_role_free`), so the refusal comes unhidden."""
    loss = referee_loss(person, tokens, shown=shown, scope=scope)
    if loss is None:
        return None
    try:
        _check_referee_roles_free(person)
    except ValidationError:
        return None
    return loss


def refuse_referee_loss(person, tokens, *, shown) -> None:
    """The people grid: no taking away the last referee role here (``ValidationError``). A
    referee with a match or a calendar-item seat gets that refusal first, as before."""
    if loss := referee_loss(person, tokens, shown=shown):
        _check_referee_roles_free(person)
        raise ValidationError(
            f"{loss} Do it on {person.full_name}'s page, which asks you to confirm."
        )


def referee_delete_refusal(person) -> str | None:
    """Why deleting ``person`` is refused: the refusal for taking away all their referee roles
    (a match or a calendar-item seat); None when it is not."""
    try:
        check_referee_free(person, "they cannot be deleted")
    except ValidationError as error:
        return error.messages[0]
    return None


def referee_delete_loss(person) -> str | None:
    """What deleting ``person`` takes with their referee record, as when its last role goes;
    None without a referee record. The caller has checked :func:`referee_delete_refusal`."""
    from soccer.models import Referee

    referee = Referee.objects.filter(person=person).first()
    if referee is None:
        return None
    return _loss_sentence(person, referee, "Deleting them deletes")


def check_referee_free(person, blocked: str) -> None:
    """``ValidationError`` while ``person``'s referee has a match (played or still to play) or a
    calendar-item seat: the record keeps them. ``blocked`` says what is refused, as the clause
    after "so" ("they cannot be deleted"); without any, the record may go, and its leagues,
    conflicts and calendar feed link with it."""
    from core.team_events.models import TeamEventReferee
    from soccer.models import Match

    matches = list(
        Match.objects.filter(match_referees__referee__person=person).distinct().order_by("pk")
    )
    if matches:
        raise ValidationError(
            f"{person.full_name} is the referee of {len(matches)} match(es), played or still to "
            f"play ({_first_few(str(match) for match in matches)}), so {blocked}: the referee "
            "keeps their matches. Matches not yet played can be unassigned first; to stop "
            "scheduling them, set them inactive in the Referee card of their page."
        )
    items = list(
        TeamEventReferee.objects.filter(referee__person=person)
        .order_by("teamevent__starts_at", "teamevent__name")
        .values_list("teamevent__name", flat=True)
    )
    if items:
        raise ValidationError(
            f"{person.full_name} is the referee of {len(items)} calendar item(s) "
            f"({_first_few(items)}), so {blocked}: take them off the item(s) first, or set them "
            "inactive in the Referee card of their page."
        )


def _first_few(names, limit=5) -> str:
    names = list(names)
    return ", ".join(names[:limit]) + (
        f" and {len(names) - limit} more" if len(names) > limit else ""
    )
