"""Taking away a person's last referee role, or deleting the person, deletes their referee record
(``core.people.service._remove_referee``, ``PersonDeleteView``). A referee with a match or a
calendar-item seat keeps the record: :func:`check_referee_free` refuses both, naming the action.
Without any, the person's page and the delete page ask first, naming what goes with it
(:func:`referee_loss`, :func:`referee_delete_loss`); the people grid refuses and sends the user
to the person's page. CSV imports and the other service callers do not ask."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, ngettext_lazy

from core.people.models import RoleAssignment

# Why a referee stays, by what is refused (:func:`check_referee_free`'s ``blocked``).
_DELETE = "they cannot be deleted"  # not translated
_TAKE_ROLE = "the referee role cannot be taken away"  # not translated
_TAKE_ROLES = "their referee roles cannot be taken away"  # not translated
_KEPT_BY_MATCHES = {
    _DELETE: ngettext_lazy(
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "they cannot be deleted: the referee keeps their matches.",
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "they cannot be deleted: the referee keeps their matches.",
        "n",
    ),
    _TAKE_ROLE: ngettext_lazy(
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "the referee role cannot be taken away: the referee keeps their matches.",
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "the referee role cannot be taken away: the referee keeps their matches.",
        "n",
    ),
    _TAKE_ROLES: ngettext_lazy(
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "their referee roles cannot be taken away: the referee keeps their matches.",
        "%(name)s is the referee of %(n)s match(es), played or still to play (%(list)s), so "
        "their referee roles cannot be taken away: the referee keeps their matches.",
        "n",
    ),
}
_KEPT_BY_ITEMS = {
    _DELETE: ngettext_lazy(
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so they cannot be "
        "deleted: take them off the item(s) first, or set them inactive in the Referee card of "
        "their page.",
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so they cannot be "
        "deleted: take them off the item(s) first, or set them inactive in the Referee card of "
        "their page.",
        "n",
    ),
    _TAKE_ROLE: ngettext_lazy(
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so the referee role "
        "cannot be taken away: take them off the item(s) first, or set them inactive in the "
        "Referee card of their page.",
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so the referee role "
        "cannot be taken away: take them off the item(s) first, or set them inactive in the "
        "Referee card of their page.",
        "n",
    ),
    _TAKE_ROLES: ngettext_lazy(
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so their referee roles "
        "cannot be taken away: take them off the item(s) first, or set them inactive in the "
        "Referee card of their page.",
        "%(name)s is the referee of %(n)s calendar item(s) (%(list)s), so their referee roles "
        "cannot be taken away: take them off the item(s) first, or set them inactive in the "
        "Referee card of their page.",
        "n",
    ),
}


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
    return _(
        "Taking away the referee role deletes %(name)s's referee record: their %(leagues)s, "
        "%(conflicts)s, experience level, past tournaments, organizations and calendar feed link."
    ) % _lost(person, referee)


def _lost(person, referee) -> dict[str, str]:
    """What the two sentences about a deleted referee record name."""
    leagues = referee.league_eligibilities.count()
    conflicts = referee.conflicts.count()
    return {
        "name": person.full_name,
        "leagues": ngettext("%(n)s referee league", "%(n)s referee leagues", leagues)
        % {"n": leagues},
        "conflicts": ngettext("%(n)s team conflict", "%(n)s team conflicts", conflicts)
        % {"n": conflicts},
    }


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
            f"{loss} "
            + _("Do it on %(name)s's page, which asks you to confirm.") % {"name": person.full_name}
        )


def referee_delete_refusal(person) -> str | None:
    """Why deleting ``person`` is refused: the refusal for taking away all their referee roles
    (a match or a calendar-item seat); None when it is not."""
    try:
        check_referee_free(person, _DELETE)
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
    return _(
        "Deleting them deletes %(name)s's referee record: their %(leagues)s, %(conflicts)s, "
        "experience level, past tournaments, organizations and calendar feed link."
    ) % _lost(person, referee)


def check_referee_free(person, blocked: str) -> None:
    """``ValidationError`` while ``person``'s referee has a match (played or still to play) or a
    calendar-item seat: the record keeps them. ``blocked`` says what is refused, as a key of the
    sentences above ("they cannot be deleted"); without any, the record may go, and its leagues,
    conflicts and calendar feed link with it."""
    from core.team_events.models import TeamEventReferee
    from soccer.models import Match

    matches = list(
        Match.objects.filter(match_referees__referee__person=person).distinct().order_by("pk")
    )
    if matches:
        raise ValidationError(
            _KEPT_BY_MATCHES[blocked]
            % {
                "name": person.full_name,
                "n": len(matches),
                "list": _first_few(str(match) for match in matches),
            }
            + " "
            + _(
                "Matches not yet played can be unassigned first; to stop scheduling them, set "
                "them inactive in the Referee card of their page."
            )
        )
    items = list(
        TeamEventReferee.objects.filter(referee__person=person)
        .order_by("teamevent__starts_at", "teamevent__name")
        .values_list("teamevent__name", flat=True)
    )
    if items:
        raise ValidationError(
            _KEPT_BY_ITEMS[blocked]
            % {"name": person.full_name, "n": len(items), "list": _first_few(items)}
        )


def _first_few(names, limit=5) -> str:
    names = list(names)
    shown = ", ".join(names[:limit])
    if len(names) <= limit:
        return shown
    return _("%(names)s and %(n)s more") % {"names": shown, "n": len(names) - limit}
