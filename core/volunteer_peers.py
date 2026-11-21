"""Approved volunteers (VOL-1 b, CONCEPT3-2 a, VOL-9 a): who may give or take back roles.

Under "Waiting for approval", a volunteer who may decide requests also sees every approved
volunteer of the tournament (everyone holding a staff role) with tick boxes for **only the roles
the viewer holds themselves**. A role may be given to anyone; it may be taken back only by the
volunteer who granted it, or by its holder for themselves. Hosts have the full grid on Volunteer
Accounts instead, and this panel is not shown to them.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.default_roles import assignable_keys
from core.models_people import Person
from core.people import held_permissions, role_names
from core.roles import ROLES, Cap, Sport
from core.scopes import is_linked_referee


@dataclass(frozen=True)
class PeerColumn:
    """One role column of the panel: the permission key and the name the role has here."""

    key: str
    label: str


def may_manage_peers(user, tournament, staff) -> bool:
    """Committees, and (as the host allows) other volunteers and referees: the same people who
    may decide a volunteer request (``core.volunteer_requests.decider_kind``)."""
    if not user.is_authenticated:
        return False
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        return True
    if any(Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in Sport):
        return True
    if (
        tournament.volunteers_may_decide_requests
        and tournament.people.filter(user=user, status=Person.Status.APPROVED).exists()
    ):
        return True
    # The shared, remembered referee check: the dashboard and its sidebar ask it once.
    return bool(
        tournament.referees_may_decide_requests and is_linked_referee(user, tournament.slug)
    )


def viewer_columns(user, tournament) -> list[PeerColumn]:
    """The roles the viewer may give: the ones they hold (committee roles stay with hosts),
    each by the name it has in the tournament (``core.people.role_names``)."""
    allowed = assignable_keys(user, tournament)
    names = role_names(tournament)
    return [PeerColumn(key, names[key]) for key in ROLES if key in allowed]


def can_take_back(actor, person, grant) -> bool:
    """VOL-9 a: only the volunteer who granted a role, or its holder for themselves."""
    return person.pk == actor.pk or (
        grant.granted_by_id is not None and grant.granted_by_id == actor.pk
    )


def peer_rows(user, tournament) -> list[dict]:
    """One row per approved volunteer: cells for the viewer's roles, each with ``checked``,
    ``removable`` and who granted it."""
    columns = viewer_columns(user, tournament)
    held: dict[int, dict] = {}
    for grant in (
        held_permissions(person__tournament=tournament, person__user__isnull=False)
        .select_related("person__user", "role", "granted_by")
        .order_by("person__user__email", "role__permission")
    ):
        key = grant.role.permission
        if key not in ROLES:
            continue
        holder = grant.person.user
        entry = held.setdefault(holder.pk, {"user": holder, "grants": {}})
        entry["grants"][key] = grant
    rows = []
    for entry in held.values():
        cells = []
        for role in columns:
            grant = entry["grants"].get(role.key)
            cells.append(
                {
                    "role": role,
                    "checked": grant is not None,
                    "granted_by": grant.granted_by if grant else None,
                    "locked": grant is not None and not can_take_back(user, entry["user"], grant),
                }
            )
        entry["cells"] = cells
        entry["name"] = entry["user"].get_full_name() or entry["user"].email
        rows.append(entry)
    return rows
