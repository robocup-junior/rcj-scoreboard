"""Default roles for people added to a tournament (#413).

The tournament stores the roles it does NOT give by default
(``Tournament.default_roles_excluded``), so the default set is every staff role except
those, and a role added to the code later is a default at once. It also stores whether it also applies to people who added
themselves or were added by another volunteer. "Host" is a membership, never a staff
role, so no default ever grants it.

Forms pre-tick :func:`default_role_keys_for`; paths with no form call
:func:`grant_default_roles`.
"""

from contextlib import nullcontext
from dataclasses import dataclass

from core.activity.audit import audit_context
from core.roles import ROLES
from core.scopes import grantable_roles, staff_snapshot
from core.volunteers.builtin_roles import add_grant, notify_grant

HOST_ADDED = "host"
SELF_ADDED = "self"  # open sign-up, peer invites: nothing uses it yet


def configured_keys(tournament) -> list[str]:
    """The tournament's default role set, in role order, without unknown keys."""
    excluded = set(tournament.default_roles_excluded or ())
    return [key for key in ROLES if key not in excluded]


def default_role_keys_for(
    tournament, actor=None, *, added_by=HOST_ADDED, limit_to=None
) -> list[str]:
    """The staff role keys a newly added person gets by default.

    Only roles ``actor`` may grant: a committee member never hands out the other
    sport's roles or a committee role. Without an actor the whole default set applies,
    committee roles included. Referee links supply the creator or saving actor and
    exclude committee roles when no explicit referee role choice was posted.
    ``added_by=SELF_ADDED`` yields nothing when the tournament switched that off.
    ``limit_to`` (a set of role keys) narrows the result: a peer approver grants at most the
    roles they hold themselves.
    """
    if added_by == SELF_ADDED and not tournament.default_roles_for_self_added:
        return []
    keys = configured_keys(tournament)
    if limit_to is not None:
        keys = [key for key in keys if key in limit_to]
    if actor is None:
        return keys
    allowed = {role.key for role in grantable_roles(actor, tournament)}
    return [key for key in keys if key in allowed]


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
    return frozenset(own | {role.key for role in grantable_roles(actor, tournament)})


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
    """The checkbox list for "these roles are granted": every role, the unavailable disabled.

    Pre-ticked: the tournament's default roles (everything except host unless the tournament
    excluded some) that ``actor`` may give, or ``ticked`` (a re-rendered form's own choice).
    """
    if allowed is None:
        allowed = assignable_keys(actor, tournament)
    if ticked is None:
        defaults = (
            []
            if added_by == SELF_ADDED and not tournament.default_roles_for_self_added
            else configured_keys(tournament)
        )
        ticked = defaults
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


def chosen_role_keys(posted, tournament, actor) -> list[str]:
    """The keys of a posted tick list that ``actor`` may give, in role order.

    The server side of :func:`role_ticks`: a crafted post cannot add a role the form showed
    disabled, nor an unknown key such as ``host``.
    """
    allowed = assignable_keys(actor, tournament)
    posted = set(posted)
    return [key for key in ROLES if key in posted and key in allowed]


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
        return None if allowed >= frozenset(ROLES) else default_role_keys_for(tournament, actor)
    chosen = chosen_role_keys(posted, tournament, actor)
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
    keys=None,
    limit_to=None,
    skip_committee=False,
) -> list[str]:
    """Give ``person`` the default roles and mail them once; returns the keys newly granted.

    For grants with no role form: referee links pass their creator at login or the saving
    actor on the referee form, and use ``skip_committee=True`` to grant only non-committee
    defaults that actor may grant. ``granted_by`` is recorded on each grant. An inactive
    account or an archived tournament gets nothing. No ``request``: no mail. ``reason`` is recorded on
    the audit entries (``additional_data["reason"]``): grants with no signed-in actor need
    it to explain themselves in the Activity log. ``keys`` is an explicit tick list instead
    of the default set: unknown keys are dropped and ``actor`` limits what may be given.
    ``skip_committee`` leaves committee roles out when no explicit role choice was posted.
    Without ``granted_by`` the mail says the roles came automatically; ``actor`` only limits
    which roles may be granted.
    """
    if not person.is_active or tournament.is_archived:
        return []
    if keys is None:
        keys = default_role_keys_for(tournament, actor, added_by=added_by, limit_to=limit_to)
    elif actor is not None:
        keys = chosen_role_keys(keys, tournament, actor)
    else:
        keys = [key for key in ROLES if key in set(keys)]
    if skip_committee:
        keys = [key for key in keys if not ROLES[key].committee]
    with audit_context(additional_data={"reason": reason}) if reason else nullcontext():
        newly = [key for key in keys if add_grant(tournament, person, key, granted_by)[1]]
    if newly and request is not None:
        notify_grant(
            request,
            person,
            tournament,
            [ROLES[key].label for key in newly],
            automatic=granted_by is None,
        )
    return newly
