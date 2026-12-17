"""Limits on a league organizer's role: the leagues of its sport it runs.

A committee role (``core.roles.Role.committee``) may be limited to some leagues of its sport
(``RoleAssignment.limited`` and ``leagues``). Only the explicit "No limit" choice lifts a limit:
the role then runs every league of its sport. A limit with no league picked is refused, but a role
still limited once all its leagues were deleted (``limited`` with no league listed) stays limited
and grants nothing, so deleting a league never widens access; the person's page warns about it
(:func:`empty_limits`). Only an organizer sets a limit; a limited league organizer cannot give
roles (``core.people.service``).
"""

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from core.models import League
from core.people.models import Role, RoleAssignment
from core.people.service import held_permissions, may_edit_roles
from core.roles import ROLES
from core.web.widgets import PickList

NO_LEAGUE = "Pick at least one league, or choose No limit"


def _committee_keys() -> list[str]:
    return [key for key, role in ROLES.items() if role.committee]


def field_name(permission: str) -> str:
    """The form field that carries the league limit of the committee role ``permission``."""
    return "league_limit_" + permission.replace(".", "_")


def no_limit_name(permission: str) -> str:
    """The form field that lifts the limit of the committee role ``permission`` (a tick)."""
    return "no_limit_" + permission.replace(".", "_")


def held_in_league(league, *q, **where):
    """:func:`core.people.service.held_permissions` in ``league``'s tournament that count in
    ``league``: a league organizer limited to other leagues is left out."""
    return held_permissions(
        Q(limited=False) | Q(leagues=league),
        *q,
        person__tournament_id=league.tournament_id,
        **where,
    )


def _limited(person) -> dict[str, list[int]]:
    """The league ids of each limited committee role ``person`` holds, by permission key."""
    if person.pk is None:
        return {}
    return {
        assignment.role.permission: [league.pk for league in assignment.leagues.all()]
        for assignment in RoleAssignment.objects.filter(person=person, limited=True)
        .select_related("role")
        .prefetch_related("leagues")
    }


def shown_limits(person) -> str:
    """The limits of ``person``'s committee roles as the person's page shows them (it posts them
    back as ``shown_limits``): ``"soccer.committee:3,5"`` per limited role, space-separated; a
    role with no limit is left out."""
    return " ".join(
        f"{key}:{','.join(map(str, sorted(ids)))}" for key, ids in sorted(_limited(person).items())
    )


def _read_shown(text: str) -> dict[str, set[int]]:
    """The league ids per limited role in a posted :func:`shown_limits`."""
    shown = {}
    for token in text.split():
        key, _, ids = token.partition(":")
        shown[key] = {int(pk) for pk in ids.split(",") if pk.isdigit()}
    return shown


def empty_limits(person) -> list[str]:
    """The names of ``person``'s roles limited to leagues that were all deleted: they grant
    nothing until an organizer picks leagues or lifts the limit."""
    return list(
        RoleAssignment.objects.filter(person=person, limited=True, leagues__isnull=True)
        .order_by("role__position", "role__name")
        .values_list("role__name", flat=True)
    )


def limit_fields(tournament, person) -> dict[str, forms.Field]:
    """Per committee role the tournament has that has leagues of its sport (or that ``person``
    holds limited, so a limit whose leagues are all gone can be lifted), for an organizer editing
    ``person`` (unsaved people hold no limits yet): the "No limit" tick, ticked unless the role is
    limited, and the league pick."""
    roles = Role.objects.filter(tournament=tournament, permission__in=_committee_keys())
    limited = _limited(person)
    fields = {}
    for role in roles:
        sport = ROLES[role.permission].sport
        leagues = League.objects.filter(tournament=tournament, league_type=sport)
        if role.permission not in limited and not leagues.exists():
            continue
        fields[no_limit_name(role.permission)] = forms.BooleanField(
            required=False,
            initial=role.permission not in limited,
            widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
            label=f"{role.name}: no limit (every {sport.label} league)",
        )
        fields[field_name(role.permission)] = forms.ModelMultipleChoiceField(
            queryset=leagues.order_by("name"),
            required=False,
            initial=limited.get(role.permission, []),
            label=f"Leagues of {role.name}",
            help_text=(
                f"With No limit unticked, this organizer runs only the {sport.label} leagues "
                "picked here."
            ),
            widget=PickList(noun="leagues selected"),
        )
    return fields


def limit_errors(person, data, ticked) -> list[tuple[str, str]]:
    """``(field, message)`` for each limit in ``data`` (the form's cleaned data) that cannot be
    saved for ``person``, who will hold the roles ``ticked`` (permission keys): leagues for a
    role not ticked, leagues with No limit, or a limit with no league. A limit left as stored,
    with all its leagues deleted, saves as it is."""
    stored = _limited(person)
    errors = []
    for key in _committee_keys():
        name = field_name(key)
        if name not in data:  # not shown, or not valid
            continue
        picked, no_limit = data[name], data.get(no_limit_name(key))
        if key not in ticked:
            if picked:
                errors.append((name, "Give this role too, or clear its leagues."))
        elif no_limit and picked:
            errors.append((name, "Clear these leagues, or untick No limit."))
        elif not no_limit and not picked and stored.get(key) != []:
            errors.append((name, NO_LEAGUE))
    return errors


def set_league_limit(assignment: RoleAssignment, leagues, *, limited: bool, by=None) -> None:
    """Limit the committee role of ``assignment`` to ``leagues`` (``limited``: at least one), or
    lift its limit (not ``limited``: none). ``by``, the organizer making the change (None: code),
    must be an organizer of the tournament. Interview assignments the person may no longer
    hold go with a narrowed limit."""
    from interviews.models import drop_lost_interview_assignments

    role = ROLES.get(assignment.role.permission)
    if role is None or not role.committee:
        raise ValidationError("Only a league organizer role can be limited to leagues.")
    tournament = assignment.person.tournament
    if by is not None and not may_edit_roles(by, tournament):
        raise PermissionDenied("Only an organizer limits a league organizer to leagues.")
    leagues = list(leagues)
    if limited and not leagues:
        raise ValidationError(NO_LEAGUE)
    if not limited and leagues:
        raise ValidationError("A role with no limit takes no leagues.")
    if any(lg.tournament_id != tournament.pk or lg.league_type != role.sport for lg in leagues):
        raise ValidationError("Pick leagues of this tournament and of the role's sport.")
    with transaction.atomic():
        assignment.limited = limited
        assignment.save(update_fields=["limited"])
        assignment.leagues.set(leagues)
        drop_lost_interview_assignments(assignment.person)


def save_league_limits(person, data, *, shown=None, by=None) -> None:
    """Apply the limits picked in the form (``data``: its cleaned data, checked by
    :func:`limit_errors`) to ``person``'s committee roles: limited unless No limit is ticked.
    Fields the form did not show (a non-organizer's) are left alone, and so is a limit the page
    posts back as it showed it (``shown``: :func:`shown_limits` when the page was opened; None:
    as stored now), so a page opened before another organizer changed it does not undo that."""
    if shown is None:
        before = {key: set(ids) for key, ids in _limited(person).items()}
    else:
        before = _read_shown(shown)
    assignments = (
        RoleAssignment.objects.filter(person=person, role__permission__in=_committee_keys())
        .select_related("role", "person__tournament")
        .prefetch_related("leagues")
    )
    for assignment in assignments:
        key = assignment.role.permission
        name = field_name(key)
        if name not in data:
            continue
        limited = not data[no_limit_name(key)]
        picked = data[name] if limited else []
        wanted = {league.pk for league in picked}
        if limited == (key in before) and (not limited or wanted == before[key]):
            continue
        current = {league.pk for league in assignment.leagues.all()}
        if assignment.limited != limited or current != wanted:
            set_league_limit(assignment, picked, limited=limited, by=by)
