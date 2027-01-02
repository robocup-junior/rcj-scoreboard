"""The roles a volunteer page offers, and assigning them there.

The volunteer pages address a role by a token: a permission key for a role carrying a
permission set, else the role's pk as a string. A person giving roles goes through the gate
:func:`core.people.service.assignable_roles`; :func:`assign_roles` applies it to a whole page.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils.translation import gettext_lazy as _

from core.models import League
from core.people.models import Person, Role, RoleAssignment
from core.people.names import shown_role, shown_role_label, shown_role_name
from core.people.service import (
    assignable_roles,
    check_referee_role_free,
    give_role,
    held_permissions,
    link_account,
    permission_role,
    refused_message,
    take_role,
)
from core.roles import ROLES, SPORTS_ORDERED

GENERAL_GROUP_LABEL = _("General Volunteers")
DEACTIVATED = _("%(email)s is deactivated, so they cannot be given staff roles.")


# -- the roles a volunteer page offers ------------------------------------------------


@dataclass(frozen=True)
class RoleOption:
    """One role a volunteer page can show or assign, built-in or custom."""

    token: str  # a permission key, or a custom role's pk as a string
    label: str  # "Rescue judge", "RMZ Judge"
    name: str  # the short column header: the label, or the custom role's bare name
    league: object = None
    sport: str = ""  # a custom role's sport ("" for a role of no sport)
    referee: bool = False  # the referee role: taking it away deletes the referee record

    @property
    def builtin(self) -> bool:
        return self.token in ROLES

    @property
    def league_type(self) -> str:
        """The sport the role belongs to ("" for a role of no sport)."""
        return ROLES[self.token].sport.value if self.builtin else self.sport

    @property
    def group_key(self):
        """A role groups by its sport, never by how it is stored (a permission key or not): a
        built-in role with the sport's other roles that have no league (the Referee role is a
        Soccer role like Soccer committee); a custom one by its league, else by its sport; None:
        a general role of no sport."""
        if self.builtin:
            return self.league_type
        if self.league is not None:
            return self.league.pk
        return self.sport or None


@dataclass(frozen=True)
class RoleGroup:
    label: str
    league: object  # the League, or None for the built-in, general and sport groups
    options: list
    sport: str = ""  # the sport of a group of roles with a sport but no league


def league_label(league) -> str:
    """``League.__str__`` appends the tournament, which is noise inside one tournament."""
    return f"{league.abbrev} · {league.name}"


def role_names(tournament) -> dict[str, str]:
    """``{permission key: name}``: what each built-in role is called here, the stored name of the
    role carrying it (organizers may rename it on the Roles page), else its ``display_label``.
    ``tournament`` may be its slug (the sidebar knows only that). The names as stored: a page
    shows each through ``core.people.names.shown_role_name``."""
    where = (
        {"tournament__slug": tournament}
        if isinstance(tournament, str)
        else {"tournament": tournament}
    )
    names = {key: preset.display_label for key, preset in ROLES.items()}
    names.update(
        Role.objects.filter(**where, permission__in=list(ROLES)).values_list("permission", "name")
    )
    return names


def role_options(tournament) -> list[RoleOption]:
    """The built-in roles (by the name they have here), then the tournament's custom roles in
    their order, named in the reader's language."""
    names = {key: shown_role_name(name) for key, name in role_names(tournament).items()}
    return [
        *(RoleOption(key, names[key], names[key]) for key in ROLES),
        *(
            RoleOption(
                str(r.pk),
                shown_role_label(r, tournament),
                shown_role(r, tournament),
                r.league,
                r.sport,
                referee=r.is_referee,
            )
            for r in tournament.roles.filter(permission="").select_related("league")
        ),
    ]


def sport_options(tournament, sport: str) -> list[RoleOption]:
    """The roles of one sport's people: that sport's and the general ones (those without a
    sport); for the whole tournament (``sport=""``) every role."""
    options = role_options(tournament)
    return [option for option in options if option.league_type in ("", sport)] if sport else options


def editable_options(tournament, sport: str, *, organizer: bool) -> list[RoleOption]:
    """The roles a People page of ``sport`` shows and sets: an organizer every one of them, a
    sport's committee all but the committee roles (:func:`assignable_roles` has the last word)."""
    options = sport_options(tournament, sport)
    if organizer:
        return options
    return [option for option in options if not (option.builtin and ROLES[option.token].committee)]


def group_options(options, leagues) -> list[RoleGroup]:
    """Options grouped: general roles, then each sport's roles without a league (its built-in
    roles, then custom ones: Soccer committee ... Referee), then each league that has roles.

    Leagues come in the order ``leagues`` gives them; one without roles has no group.
    """
    by_group: dict[object, list[RoleOption]] = {}
    for option in options:
        by_group.setdefault(option.group_key, []).append(option)
    groups = []
    if None in by_group:
        groups.append(RoleGroup(GENERAL_GROUP_LABEL, None, by_group[None]))
    groups += [
        RoleGroup(sport.label, None, by_group[sport.value], sport=sport.value)
        for sport in SPORTS_ORDERED
        if sport.value in by_group
    ]
    groups += [
        RoleGroup(league_label(league), league, by_group[league.pk])
        for league in leagues
        if league.pk in by_group
    ]
    return groups


# -- who holds which role, as tokens --------------------------------------------------


def held_builtins(people) -> dict[int, set[str]]:
    """``{person pk: permission keys they hold}`` for ``people``."""
    people = list(people)
    held = {person.pk: set() for person in people}
    for person_id, key in held_permissions(person__in=people).values_list(
        "person_id", "role__permission"
    ):
        held[person_id].add(key)
    return held


def assigned_tokens(people) -> dict[int, set[str]]:
    """Every role each person holds, as tokens: custom assignments plus permission keys."""
    people = list(people)
    tokens = held_builtins(people)
    for person_id, role_id in RoleAssignment.objects.filter(
        person__in=people, role__permission=""
    ).values_list("person_id", "role_id"):
        tokens[person_id].add(str(role_id))
    return tokens


def holding(queryset, token):
    """``queryset`` narrowed to people holding the role ``token``."""
    if token in ROLES:
        return queryset.filter(
            Exists(held_permissions(person=OuterRef("pk"), role__permission=token))
        )
    return queryset.filter(assignments__role_id=int(token))


def without_roles(queryset):
    """``queryset`` narrowed to people holding no role at all, built-in or custom."""
    return queryset.filter(assignments__isnull=True)


# -- assigning on the volunteer pages -----------------------------------------------


def _grant_staff(person, key: str, by) -> bool:
    """Give ``person`` (and the sign-in account it links) the permission set ``key``; True if
    it is new. No gate: callers check what ``by`` may give."""
    user = link_account(person)
    role = permission_role(person.tournament, key)
    if RoleAssignment.objects.filter(person=person, role=role).exists():
        return False
    if not user.is_active:
        raise ValidationError(DEACTIVATED % {"email": user.email})
    return give_role(person, role, by=by)[1]


def grant_staff_defaults(person, keys, *, by) -> list[str]:
    """Give ``person`` each permission set of ``keys``, skipping what cannot be given.

    For default roles (#413), which are a convenience: a missing email, an account
    linked to another person or a deactivated one yields no grant, never an error.
    Returns the keys newly granted.
    """
    granted = []
    for key in keys:
        try:
            with transaction.atomic():
                if _grant_staff(person, key, by):
                    granted.append(key)
        except ValidationError:
            break
    return granted


def guarded_tokens(options) -> set[str]:
    """Roles a page must have shown to take away: permission roles and the referee role."""
    return ROLES.keys() | {option.token for option in options if option.referee}


def assign_roles(person, tokens, *, by, shown=None, scope=None) -> list[str]:
    """Give ``person`` exactly ``tokens`` (unknown pks ignored, held roles outside ``scope`` stay);
    return the new permission keys. :func:`guarded_tokens` (the referee role owns the referee
    record) change by what differs from ``shown`` (default: held): given only if not shown, taken
    only if shown, so an old page never takes a role it could not show or gives back one taken
    meanwhile. A change ``by`` may not make (:func:`assignable_roles`) raises, changing nothing."""
    tournament = person.tournament
    tokens = set(tokens)
    held = assigned_tokens([person])[person.pk]
    if scope is not None:
        held &= set(scope)
    held_keys = held & ROLES.keys()
    shown = set(held if shown is None else shown)
    wanted_keys = tokens & ROLES.keys()
    add_keys = sorted((wanted_keys - shown) - held_keys)
    drop_keys = sorted((shown - wanted_keys) & held_keys)
    wanted_pks = {int(t) for t in tokens if t.isdigit()}
    held_pks = {int(t) for t in held if t.isdigit()}
    custom = tournament.roles.filter(permission="").in_bulk(wanted_pks ^ held_pks)
    gone = {pk for pk, r in custom.items() if r.is_referee and str(pk) in shown}
    add_custom = [custom[pk] for pk in sorted(wanted_pks - held_pks - gone) if pk in custom]
    kept = {pk for pk, r in custom.items() if r.is_referee and str(pk) not in shown}
    drop_custom = [custom[pk] for pk in sorted(held_pks - wanted_pks - kept) if pk in custom]
    drop_roles = [
        *drop_custom,
        *Role.objects.filter(assignments__person=person, permission__in=drop_keys),
    ]
    changes = [*add_custom, *drop_roles, *(permission_role(tournament, k) for k in add_keys)]
    if changes:
        allowed = set(assignable_roles(by, tournament).values_list("pk", flat=True))
        if refused := [role for role in changes if role.pk not in allowed]:
            raise ValidationError(refused_message(shown_role_label(r, tournament) for r in refused))
    check_referee_role_free(person, drop_roles)
    for role in add_custom:
        give_role(person, role, by=by)
    newly_granted = [key for key in add_keys if _grant_staff(person, key, by)]
    for role in drop_roles:
        take_role(person, role)
    return newly_granted


def merge_into_builtin(role, key: str, *, by) -> list[tuple]:
    """Replace a custom role by the permission role ``key``: its holders get that role.

    For a custom role that means one of the app's own (an earlier "RL Judge" for Rescue
    judge). The custom role is deleted. Returns ``(person, newly granted keys)`` pairs for
    the caller to mail. No gate: only organizers reach it (:func:`may_edit_roles`).
    """
    holders = list(Person.objects.filter(assignments__role=role))
    granted = [(person, [key] if _grant_staff(person, key, by) else []) for person in holders]
    role.delete()
    return granted


def attach_role_summaries(people, options):
    """Attach ``assigned_tokens`` and ``role_summary`` to each person in one pass."""
    tokens = assigned_tokens(people)
    for person in people:
        person.assigned_tokens = tokens[person.pk]
        person.role_summary = [
            option.label for option in options if option.token in person.assigned_tokens
        ]


def grid_groups(leagues, options, *, league_type="", people=()) -> list:
    """Grid column groups: general roles, sport-wide roles, then leagues with roles."""
    held = {token for person in people for token in person.assigned_tokens}
    hide_others = league_type in League.Type.values
    return [
        group
        for group in group_options(options, leagues)
        if (group.league is None and not group.sport)
        or any(option.builtin for option in group.options)
        or not hide_others
        or (group.league and group.league.league_type == league_type)
        or any(option.token in held for option in group.options)
    ]


def gained_warnings(tournament, people, held) -> list[str]:
    """Warnings for roles each of ``people`` newly holds compared to ``held``."""
    from django.db.models import Q

    from core.people.role_rules import role_warnings

    after = assigned_tokens(people)
    gained = {person.pk: after[person.pk] - held[person.pk] for person in people}
    if not any(gained.values()):
        return []
    pks = {int(token) for tokens in gained.values() for token in tokens if token.isdigit()}
    keys = {token for tokens in gained.values() for token in tokens if not token.isdigit()}
    roles = list(
        Role.objects.filter(tournament=tournament).filter(Q(pk__in=pks) | Q(permission__in=keys))
    )
    notes = []
    for person in people:
        own = [role for role in roles if (role.permission or str(role.pk)) in gained[person.pk]]
        notes += [f"{person.full_name}: {text}" for text in role_warnings(person, own)]
    return notes
