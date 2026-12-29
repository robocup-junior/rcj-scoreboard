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

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.activity.audit import audit_context, created_changes, log_bulk
from core.mail.volunteer_texts import address, notify_grant
from core.people.models import Role
from core.people.names import shown_role_name
from core.people.qualification_service import ensure_builtin_qualifications
from core.people.role_tokens import role_names
from core.people.service import (
    REFEREE_ROLE,
    assignable_roles,
    give_role,
    grantable_keys,
    permission_role,
    referee_role,
)
from core.roles import ROLES, Sport
from core.scopes import staff_snapshot

HOST_ADDED = "host"
SELF_ADDED = "self"  # open sign-up, peer invites: nothing uses it yet

_ORDER = {key: index for index, key in enumerate(ROLES)}
#: Where the referee role sorts: right after the last Soccer permission role, with them.
_REFEREE_AT = max(i for key, i in _ORDER.items() if ROLES[key].sport == Sport.SOCCER) + 0.5


def in_role_order(roles) -> list[Role]:
    """``roles`` with the permission roles first, in ``ROLES`` order, the referee role with the
    Soccer ones (it is one), then the others by name."""

    def place(role):
        if role.permission in _ORDER:
            return _ORDER[role.permission]
        return _REFEREE_AT if role.is_referee else len(_ORDER)

    return sorted(roles, key=lambda role: (place(role), role.name))


def default_roles_for(tournament, *, self_added: bool) -> list[Role]:
    """The tournament's default roles; none for a person who added themselves or was added by
    another volunteer when the tournament switched that off. Never a committee role nor the
    referee role, even one an older default list still holds: those are only ever given by hand
    (:func:`may_be_default`)."""
    if self_added and not tournament.default_roles_for_self_added:
        return []
    return in_role_order(r for r in tournament.default_roles.all() if may_be_default(r))


def start_role_list(tournament) -> None:
    """A new tournament's built-in roles, with every one that may be a default ticked (as the
    form starts): not the committee roles nor the referee role. Runs for every new tournament
    row (``post_save`` in ``core.models``), which also gets the built-in qualifications."""
    ensure_builtin_qualifications(tournament)
    roles = ensure_builtin_roles(tournament)
    tournament.default_roles.set([role for role in roles.values() if may_be_default(role)])


def may_give(role: Role, allowed: frozenset[str]) -> bool:
    """Whether someone who may give the permission sets ``allowed`` may give ``role``: a role
    with a set when that set is allowed, one without only when every set is (an organizer)."""
    return role.permission in allowed if role.permission else allowed >= frozenset(ROLES)


def default_roles_given_by(tournament, actor=None, *, added_by=HOST_ADDED) -> list[Role]:
    """The default roles a person added by ``actor`` gets.

    Only roles ``actor`` may grant: a committee member never hands out the other sport's roles.
    The list never holds a committee role (:func:`default_roles_for`).
    ``added_by=SELF_ADDED`` yields nothing when the tournament switched that off.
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
    tournament, never a committee role they merely hold, plus what the People pages already let
    a committee member hand out.
    """
    snapshot = staff_snapshot(actor, tournament)
    if snapshot.everything:
        return frozenset(ROLES)
    held = snapshot.grants
    own = {key for key in held if key in ROLES and not ROLES[key].committee}
    return frozenset(own | grantable_keys(actor, tournament))


def may_move_account(actor, person) -> bool:
    """Whether ``actor`` may change the sign-in e-mail (so the account) of ``person``: only if
    they could give every role ``person`` holds, or a committee member could hand a host's
    roles, or a sport's referee role, to an account of their choosing. A role with a permission
    set counts by that set; one without (the referee role, a custom role) by whether
    :func:`core.people.service.assignable_roles` offers it."""
    allowed = assignable_keys(actor, person.tournament)
    givable = None
    for assignment in person.assignments.select_related("role"):
        role = assignment.role
        if role.permission:
            if not may_give(role, allowed):
                return False
            continue
        if givable is None:
            givable = set(assignable_roles(actor, person.tournament).values_list("pk", flat=True))
        if role.pk not in givable:
            return False
    return True


@dataclass(frozen=True)
class RoleTick:
    """One checkbox of a role tick list."""

    key: str
    label: str
    summary: str
    checked: bool
    disabled: bool
    reason: str = ""


NOT_HELD_REASON = _("You can only give roles you hold yourself.")


def role_ticks(
    tournament, actor, *, ticked=None, added_by=HOST_ADDED, allowed=None, names=None
) -> list[RoleTick]:
    """The checkbox list for "these roles are granted": every permission role, the unavailable
    disabled.

    Pre-ticked: the tournament's default roles that ``actor`` may give, or ``ticked`` (the
    permission keys of a link's roles or of a re-rendered form's own choice). Each role by the
    name it has here: ``names`` is ``core.people.role_tokens.role_names(tournament)``, passed in by callers
    that build many lists.
    """
    if allowed is None:
        allowed = assignable_keys(actor, tournament)
    if ticked is None:
        ticked = [
            role.permission
            for role in default_roles_for(tournament, self_added=added_by == SELF_ADDED)
        ]
    ticked = set(ticked)
    if names is None:
        names = role_names(tournament)
    return [
        RoleTick(
            key=role.key,
            label=shown_role_name(names[key]),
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


def grant_default_roles(
    request,
    person,
    *,
    actor=None,
    added_by=HOST_ADDED,
    granted_by=None,
    reason="",
    roles=None,
    skip_committee=False,
    given=(),
    mail_given_alone=True,
    outbox=None,
) -> list[Role]:
    """Give ``person`` (a ``Person``) the default roles and mail them once; returns the roles
    newly given.

    For grants with no role form: the referee form and import pass the saving actor and use
    ``skip_committee=True`` to grant only non-committee defaults that actor may grant.
    ``granted_by`` is recorded on each grant. A person with an inactive account or of an archived
    tournament gets nothing. No ``request``: no mail; the mail goes to the person's account, or
    to their e-mail before they have one. ``reason`` is recorded on the audit entries
    (``additional_data["reason"]``): grants with no signed-in actor need it to explain themselves
    in the Activity log. ``roles`` is an explicit list instead of the default list: ``actor``
    limits what may be given. ``skip_committee`` leaves committee roles out when no explicit role
    choice was posted. ``given`` are roles the caller newly gave in the same save (the referee
    role): the one mail names them too; ``mail_given_alone=False`` sends no mail for them
    alone (the caller's own mail already says so). ``actor`` only limits which roles may be
    granted. ``outbox``: a list that collects the mails :func:`send_outbox` sends instead of
    sending them now, for a caller that mails only after its transaction commits.
    """
    tournament = person.tournament
    if (person.user_id is not None and not person.user.is_active) or tournament.is_archived:
        return []
    if roles is None:
        roles = default_roles_given_by(tournament, actor, added_by=added_by)
    elif actor is not None:
        allowed = assignable_keys(actor, tournament)
        roles = [role for role in roles if may_give(role, allowed)]
    if skip_committee:
        roles = [role for role in roles if not is_committee(role)]
    newly = []
    if roles:
        with audit_context(additional_data={"reason": reason}) if reason else nullcontext():
            newly = [role for role in roles if give_role(person, role, by=granted_by)[1]]
    mailed = [*given, *newly] if newly or mail_given_alone else []
    # To their account, else their own address (``address``); the mail names the volunteer.
    if mailed and request is not None and address(person):
        mail = (
            person,
            tournament,
            mailed,
        )
        if outbox is None:
            send_outbox([mail])
        else:
            outbox.append(mail)
    return newly


def send_outbox(outbox) -> None:
    """Send the mails :func:`grant_default_roles` collected in ``outbox``."""
    for recipient, tournament, roles in outbox:
        notify_grant(recipient, tournament, roles)


def is_committee(role: Role) -> bool:
    preset = ROLES.get(role.permission)
    return preset is not None and preset.committee


def may_be_default(role: Role) -> bool:
    """Whether ``role`` may be one of the tournament's default roles: a custom one, or a
    built-in permission role other than a committee role; never the referee role (it makes
    whoever holds it a referee, so a decider gives it by hand)."""
    return not (role.is_referee or is_committee(role))


def ensure_builtin_roles(tournament) -> dict[str, Role]:
    """Ensure the tournament's built-in permission roles and soccer referee role exist."""
    have = {
        (role.permission or REFEREE_ROLE): role
        for role in Role.objects.filter(tournament=tournament).filter(
            Q(permission__in=ROLES) | Q(is_referee=True, league=None)
        )
    }
    missing = [
        Role(
            tournament=tournament,
            name=preset.display_label,
            sport=preset.sport,
            permission=key,
        )
        for key, preset in ROLES.items()
        if key not in have
    ]
    if REFEREE_ROLE not in have:
        missing.append(
            Role(tournament=tournament, name=REFEREE_ROLE, sport=Sport.SOCCER, is_referee=True)
        )
    if missing:
        try:
            with transaction.atomic(), audit_context(additional_data={"seed": "builtin_roles"}):
                created = Role.objects.bulk_create(missing)
                log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)
            have.update((role.permission or REFEREE_ROLE, role) for role in created)
        except IntegrityError:
            roles = {key: permission_role(tournament, key) for key in ROLES}
            roles[REFEREE_ROLE] = referee_role(tournament)
            return roles
    return {key: have[key] for key in (*ROLES, REFEREE_ROLE)}
