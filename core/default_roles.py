"""Default roles for people added to a tournament (#413).

The tournament holds the default role set (``Tournament.default_roles``, every staff
role until a host narrows it) and whether it also applies to people who added
themselves or were added by another volunteer. "Host" is a membership, never a staff
role, so no default ever grants it.

Forms pre-tick :func:`default_role_keys_for`; paths with no form call
:func:`grant_default_roles`.
"""

from core.builtin_roles import add_grant, notify_grant
from core.roles import ROLES
from core.scopes import grantable_roles

HOST_ADDED = "host"
SELF_ADDED = "self"  # open sign-up, peer invites: nothing uses it yet


def configured_keys(tournament) -> list[str]:
    """The tournament's default role set, in role order, without unknown keys."""
    chosen = set(tournament.default_roles or ())
    return [key for key in ROLES if key in chosen]


def default_role_keys_for(tournament, actor=None, *, added_by=HOST_ADDED) -> list[str]:
    """The staff role keys a newly added person gets by default.

    Only roles ``actor`` may grant: a committee member never hands out the other
    sport's roles or a committee role. Without an actor (an automatic grant nobody
    clicked) committee roles are left out, since no host vouches for them.
    ``added_by=SELF_ADDED`` yields nothing when the tournament switched that off.
    """
    if added_by == SELF_ADDED and not tournament.default_roles_for_self_added:
        return []
    if actor is None:
        allowed = {key for key, role in ROLES.items() if not role.committee}
    else:
        allowed = {role.key for role in grantable_roles(actor, tournament)}
    return [key for key in configured_keys(tournament) if key in allowed]


def grant_default_roles(
    request, tournament, person, *, actor=None, added_by=HOST_ADDED, granted_by=None
) -> list[str]:
    """Give ``person`` the default roles and mail them once; returns the keys newly granted.

    For automatic grants with no form. ``actor`` scopes what may be granted (None: only
    non-committee roles); ``granted_by`` is recorded on each grant. An inactive account
    gets nothing: inactive accounts hold no rights. No ``request``: no mail.
    """
    if not person.is_active:
        return []
    keys = default_role_keys_for(tournament, actor, added_by=added_by)
    newly = [key for key in keys if add_grant(tournament, person, key, granted_by)[1]]
    if newly and request is not None:
        notify_grant(
            request,
            person,
            tournament,
            [ROLES[key].label for key in newly],
            automatic=actor is None,
        )
    return newly
