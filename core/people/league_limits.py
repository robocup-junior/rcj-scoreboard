"""Limits on a league organizer's role: the leagues of its sport it runs.

A committee role (``core.roles.Role.committee``) may be limited to some leagues of its sport
(``RoleAssignment.limited`` and ``leagues``). Picking no league in the form lifts the limit: the
role runs every league of its sport. A role still limited once all its leagues were deleted
(``limited`` with no league listed) grants nothing, so deleting a league never widens access.
Only an organizer sets a limit; a limited league organizer cannot give roles
(``core.people.service``).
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


def _committee_keys() -> list[str]:
    return [key for key, role in ROLES.items() if role.committee]


def field_name(permission: str) -> str:
    """The form field that carries the league limit of the committee role ``permission``."""
    return "league_limit_" + permission.replace(".", "_")


def held_in_league(league, *q, **where):
    """:func:`core.people.service.held_permissions` in ``league``'s tournament that count in
    ``league``: a league organizer limited to other leagues is left out."""
    return held_permissions(
        Q(limited=False) | Q(leagues=league),
        *q,
        person__tournament_id=league.tournament_id,
        **where,
    )


def limit_fields(tournament, person) -> dict[str, forms.Field]:
    """One league pick per committee role the tournament has that has leagues of its sport,
    for an organizer editing ``person`` (unsaved people hold no limits yet)."""
    roles = Role.objects.filter(tournament=tournament, permission__in=_committee_keys())
    limited = {}
    if person.pk is not None:
        limited = {
            assignment.role.permission: [league.pk for league in assignment.leagues.all()]
            for assignment in RoleAssignment.objects.filter(person=person, limited=True)
            .select_related("role")
            .prefetch_related("leagues")
        }
    fields = {}
    for role in roles:
        sport = ROLES[role.permission].sport
        leagues = League.objects.filter(tournament=tournament, league_type=sport)
        if not leagues.exists():
            continue
        fields[field_name(role.permission)] = forms.ModelMultipleChoiceField(
            queryset=leagues.order_by("name"),
            required=False,
            initial=limited.get(role.permission, []),
            label=f"Leagues of {role.name}",
            help_text=(
                f"The {sport.label} leagues this organizer runs. Leave empty to run every "
                f"{sport.label} league."
            ),
            widget=PickList(noun="leagues selected"),
        )
    return fields


def unticked_limits(data, ticked) -> list[str]:
    """The limit fields of ``data`` (the form's cleaned data) with leagues picked for a committee
    role not in ``ticked`` (permission keys): a limit on a role the person will not hold."""
    return [
        field_name(key)
        for key in _committee_keys()
        if data.get(field_name(key)) and key not in ticked
    ]


def set_league_limit(assignment: RoleAssignment, leagues, *, by=None) -> None:
    """Limit the committee role of ``assignment`` to ``leagues`` (none: unlimited). ``by``, the
    organizer making the change (None: code), must be an organizer of the tournament."""
    role = ROLES.get(assignment.role.permission)
    if role is None or not role.committee:
        raise ValidationError("Only a league organizer role can be limited to leagues.")
    tournament = assignment.person.tournament
    if by is not None and not may_edit_roles(by, tournament):
        raise PermissionDenied("Only an organizer limits a league organizer to leagues.")
    leagues = list(leagues)
    if any(lg.tournament_id != tournament.pk or lg.league_type != role.sport for lg in leagues):
        raise ValidationError("Pick leagues of this tournament and of the role's sport.")
    with transaction.atomic():
        assignment.limited = bool(leagues)
        assignment.save(update_fields=["limited"])
        assignment.leagues.set(leagues)


def save_league_limits(person, data, *, by=None) -> None:
    """Apply the limits picked in the form (``data``: its cleaned data) to ``person``'s committee
    roles. Fields the form did not show (a non-organizer's) are left alone."""
    assignments = (
        RoleAssignment.objects.filter(person=person, role__permission__in=_committee_keys())
        .select_related("role", "person__tournament")
        .prefetch_related("leagues")
    )
    for assignment in assignments:
        name = field_name(assignment.role.permission)
        if name not in data:
            continue
        picked = data[name]
        wanted = {league.pk for league in picked}
        current = {league.pk for league in assignment.leagues.all()}
        if assignment.limited != bool(wanted) or current != wanted:
            set_league_limit(assignment, picked, by=by)
