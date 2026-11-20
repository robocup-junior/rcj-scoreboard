"""Default roles for people added to a tournament (#413).

The tournament keeps a list of the roles it gives by default (``Tournament.default_roles``; a new
tournament starts with the built-in permission roles ticked on its form). It also stores whether
the list applies to people who added themselves or were added by another volunteer. "Host" is a
membership, never a role, so no default ever grants it.

Tick lists show the built-in permission roles (``core.roles.ROLES``, in that order) and post
their permission keys; :func:`chosen_roles` turns a posted list into the tournament's roles
carrying them. Forms pre-tick :func:`default_roles_for`; paths with no form call
:func:`grant_default_roles`.
"""

from contextlib import nullcontext
from dataclasses import dataclass

from core.audit import audit_context
from core.models_people import Role
from core.people import (
    ensure_builtin_roles,
    give_role,
    grantable_keys,
    notify_grant,
    permission_role,
    person_for,
)
from core.roles import ROLES
from core.scopes import staff_snapshot

HOST_ADDED = "host"
SELF_ADDED = "self"  # open sign-up, peer invites: nothing uses it yet

_ORDER = {key: index for index, key in enumerate(ROLES)}


def in_role_order(roles) -> list[Role]:
    """``roles`` with the permission roles first, in ``ROLES`` order, then the others by name."""
    return sorted(roles, key=lambda role: (_ORDER.get(role.permission, len(_ORDER)), role.name))


def default_roles_for(tournament, *, self_added: bool) -> list[Role]:
    """The tournament's default roles; none for a person who added themselves or was added by
    another volunteer when the tournament switched that off."""
    if self_added and not tournament.default_roles_for_self_added:
        return []
    return in_role_order(tournament.default_roles.all())


def start_role_list(tournament) -> None:
    """A new tournament's built-in roles, with every permission role a default (as the form
    starts ticked). Runs for every new tournament row (``post_save`` in ``core.models``)."""
    roles = ensure_builtin_roles(tournament)
    tournament.default_roles.set([role for key, role in roles.items() if key in ROLES])


def may_give(role: Role, allowed: frozenset[str]) -> bool:
    """Whether someone who may give the permission sets ``allowed`` may give ``role``: a role
    with a set when that set is allowed, one without only when every set is (an organizer)."""
    return role.permission in allowed if role.permission else allowed >= frozenset(ROLES)


def default_roles_given_by(tournament, actor=None, *, added_by=HOST_ADDED) -> list[Role]:
    """The default roles a person added by ``actor`` gets.

    Only roles ``actor`` may grant: a committee member never hands out the other sport's roles
    or a committee role. Without an actor the whole default list applies, committee roles
    included. ``added_by=SELF_ADDED`` yields nothing when the tournament switched that off.
    """
    roles = default_roles_for(tournament, self_added=added_by == SELF_ADDED)
    if actor is None:
        return roles
    allowed = grantable_keys(actor, tournament)
    return [role for role in roles if may_give(role, allowed)]


def default_keys_given_by(tournament, actor=None, *, added_by=HOST_ADDED) -> list[str]:
    """:func:`default_roles_given_by` as the permission keys a tick list posts."""
    return [
        role.permission
        for role in default_roles_given_by(tournament, actor, added_by=added_by)
        if role.permission
    ]


def assignable_keys(actor, tournament) -> frozenset[str]:
    """The role keys ``actor`` may tick when adding a person (U007, Q11a).

    A host (or admin) may give any staff role; "host" is a membership, not a role, so it is
    never on offer. Anyone else may give at most the roles they hold themselves in this
    tournament, never a committee role they merely hold, plus what the Users & roles panel
    already lets a committee member hand out.
    """
    snapshot = staff_snapshot(actor, tournament)
    if snapshot.everything:
        return frozenset(ROLES)
    held = snapshot.grants
    own = {key for key in held if key in ROLES and not ROLES[key].committee}
    return frozenset(own | grantable_keys(actor, tournament))


@dataclass(frozen=True)
class RoleTick:
    """One checkbox of a role tick list."""

    key: str
    label: str
    summary: str
    checked: bool
    disabled: bool
    reason: str = ""


def tick_label(role) -> str:
    """A role's tick label with its kind of league in front, written out by hand (VA-06; the
    bundles stay hand-written for now, TP-15 c): "Soccer scorekeeper", "Rescue judge"."""
    sport = role.sport.value.title()
    return (
        role.label
        if role.label.startswith(sport)
        else f"{sport} {role.label[0].lower()}{role.label[1:]}"
    )


NOT_HELD_REASON = "You can only give roles you hold yourself."


def role_ticks(
    tournament, actor, *, ticked=None, added_by=HOST_ADDED, allowed=None
) -> list[RoleTick]:
    """The checkbox list for "these roles are granted": every permission role, the unavailable
    disabled.

    Pre-ticked: the tournament's default roles that ``actor`` may give, or ``ticked`` (the
    permission keys of a link's roles or of a re-rendered form's own choice).
    """
    if allowed is None:
        allowed = assignable_keys(actor, tournament)
    if ticked is None:
        ticked = [
            role.permission
            for role in default_roles_for(tournament, self_added=added_by == SELF_ADDED)
        ]
    ticked = set(ticked)
    return [
        RoleTick(
            key=role.key,
            label=tick_label(role),
            summary=role.summary,
            checked=key in ticked and key in allowed,
            disabled=key not in allowed,
            reason="" if key in allowed else NOT_HELD_REASON,
        )
        for key, role in ROLES.items()
    ]


def chosen_roles(posted, tournament, actor) -> list[Role]:
    """The tournament's roles carrying the posted permission keys ``actor`` may give, in role
    order.

    The server side of :func:`role_ticks`: a crafted post cannot add a role the form showed
    disabled, nor an unknown key such as ``host``.
    """
    allowed = assignable_keys(actor, tournament)
    posted = set(posted)
    return [permission_role(tournament, key) for key in ROLES if key in posted and key in allowed]


def roles_for_keys(tournament, keys) -> list[Role]:
    """The tournament's roles carrying the permission ``keys`` (stored before roles existed),
    in role order; unknown keys are dropped."""
    keys = set(keys)
    return [permission_role(tournament, key) for key in ROLES if key in keys]


def stored_login_roles(actor, tournament, *, posted, previous, email_changed) -> list[str] | None:
    """The roles to store on a referee for the later grant at first login.

    ``posted`` is the ticked keys, or None when the post carried no tick list; ``previous`` is
    what is stored now. Clamp explicit choices to what the saving ``actor`` may give.
    None keeps the legacy default path, which checks the known creator's current authority.
    It is stored only when ``actor`` may give everything. Roles another host set that ``actor``
    cannot give stay only while the login email is unchanged: they belonged to that person.
    """
    if actor is None:
        return previous
    allowed = assignable_keys(actor, tournament)
    if posted is None:
        if previous is not None and not email_changed:
            return previous
        return None if allowed >= frozenset(ROLES) else default_keys_given_by(tournament, actor)
    chosen = [role.permission for role in chosen_roles(posted, tournament, actor)]
    kept = [] if email_changed else [key for key in previous or () if key not in allowed]
    return [*chosen, *[key for key in kept if key not in chosen]]


def grant_default_roles(
    request,
    tournament,
    person,
    *,
    actor=None,
    added_by=HOST_ADDED,
    granted_by=None,
    reason="",
    roles=None,
    skip_committee=False,
) -> list[Role]:
    """Give ``person`` the default roles and mail them once; returns the roles newly given.

    For grants with no role form: referee links pass their creator at login or the saving
    actor on the referee form, and use ``skip_committee=True`` to grant only non-committee
    defaults that actor may grant. ``granted_by`` is recorded on each grant. An inactive
    account or an archived tournament gets nothing. No ``request``: no mail. ``reason`` is recorded on
    the audit entries (``additional_data["reason"]``): grants with no signed-in actor need
    it to explain themselves in the Activity log. ``roles`` is an explicit list instead of the
    default list: ``actor`` limits what may be given.
    ``skip_committee`` leaves committee roles out when no explicit role choice was posted.
    Without ``granted_by`` the mail says the roles came automatically; ``actor`` only limits
    which roles may be granted.
    """
    if not person.is_active or tournament.is_archived:
        return []
    if roles is None:
        roles = default_roles_given_by(tournament, actor, added_by=added_by)
    elif actor is not None:
        allowed = assignable_keys(actor, tournament)
        roles = [role for role in roles if may_give(role, allowed)]
    if skip_committee:
        roles = [role for role in roles if not _is_committee(role)]
    if not roles:
        return []
    with audit_context(additional_data={"reason": reason}) if reason else nullcontext():
        holder = person_for(person, tournament, by=granted_by)
        newly = [role for role in roles if give_role(holder, role, by=granted_by)[1]]
    if newly and request is not None:
        notify_grant(
            request,
            person,
            tournament,
            [
                ROLES[role.permission].label if role.permission in ROLES else role.label
                for role in newly
            ],
            automatic=granted_by is None,
        )
    return newly


def _is_committee(role: Role) -> bool:
    preset = ROLES.get(role.permission)
    return preset is not None and preset.committee
