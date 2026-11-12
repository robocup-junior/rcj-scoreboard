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

from core.audit import audit_context
from core.builtin_roles import add_grant, notify_grant
from core.roles import ROLES
from core.scopes import grantable_roles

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
    exclude committee roles because the referee form offers no role choice.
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


def grant_default_roles(
    request,
    tournament,
    person,
    *,
    actor=None,
    added_by=HOST_ADDED,
    granted_by=None,
    reason="",
    limit_to=None,
    skip_committee=False,
) -> list[str]:
    """Give ``person`` the default roles and mail them once; returns the keys newly granted.

    For grants with no role form: referee links pass their creator at login or the saving
    actor on the referee form, and use ``skip_committee=True`` to grant only non-committee
    defaults that actor may grant. ``granted_by`` is recorded on each grant. An inactive
    account or an archived tournament gets nothing. No ``request``: no mail. ``reason`` is recorded on
    the audit entries (``additional_data["reason"]``): grants with no signed-in actor need
    it to explain themselves in the Activity log. ``skip_committee`` leaves committee roles
    out when the caller offers no explicit role choice. Without ``granted_by`` the mail
    says the roles came automatically: ``actor`` only limits which roles are granted.
    """
    if not person.is_active or tournament.is_archived:
        return []
    keys = default_role_keys_for(tournament, actor, added_by=added_by, limit_to=limit_to)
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
