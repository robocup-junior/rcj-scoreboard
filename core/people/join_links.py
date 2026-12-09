"""Default join links (P-V1): one "<Discipline> volunteers" link per discipline that has a league.

Created on the first visit of the People step; afterwards every setting of a link
(label, roles, auto-approve, on/off) is the host's to edit. The creation is idempotent by label,
so a link the host turned off or edited is never created again under the same label, and a
deleted default link is not created again at all (:func:`forget_default`).
"""

from __future__ import annotations

from core.models import JoinLink, League, TodoDismissal
from core.people.applications import peer_roles
from core.people.models import Role
from core.people.service import permission_role
from core.roles import ROLES
from core.scopes import is_linked_referee

NO_ROLES_WARNING = "No roles: whoever joins gets nothing to do."


def discipline_label(league_type: str) -> str:
    return f"{League.Type(league_type).label} volunteers"


def discipline_roles(tournament, league_type: str) -> list[Role]:
    """The tournament's permission roles of a discipline that may be a default (never a
    committee role); none for a discipline without."""
    return [
        permission_role(tournament, r.key)
        for r in ROLES.values()
        if r.sport.value == league_type and not r.committee
    ]


def may_see_join_links(user, tournament, staff) -> bool:
    """Whether the dashboard's "Invite people" card (the join links as QR codes) shows to ``user``.

    Only while the host shows the links to members (``show_join_link_to_members``), the
    tournament is not archived and its people do not come from the slot manager (which serves no
    join links). Then: organizers (and admins), staff with a role, linked referees, and volunteers
    who may decide applications (``core.people.applications.peer_roles``: the host allows it and
    they hold a role of a sport). Nobody else: not the public, not other volunteers.
    """
    if (
        not tournament.show_join_link_to_members
        or tournament.uses_slot_manager
        or tournament.is_archived
        or not user.is_authenticated
    ):
        return False
    return (
        staff.has_role
        or is_linked_referee(user, tournament.slug)
        or peer_roles(user, tournament).exists()
    )


def _forgotten_key(league_type: str) -> str:
    return f"join-link-default-deleted:{league_type}"


def forget_default(link, actor=None) -> None:
    """Before ``link`` is deleted: if it is a default link, remember not to make it again."""
    if link.seed_discipline:
        TodoDismissal.objects.get_or_create(
            tournament=link.tournament,
            key=_forgotten_key(link.seed_discipline),
            defaults={"dismissed_by": actor},
        )


def ensure_default_join_links(tournament, actor=None) -> list[JoinLink]:
    """Create the missing default links; returns the ones created now. None when the tournament's
    people come from the slot manager: it serves no join links (Ruling BA)."""
    if tournament.uses_slot_manager:
        return []
    present = set(tournament.leagues.values_list("league_type", flat=True))
    existing = set(tournament.join_links.values_list("label", flat=True))
    forgotten = set(
        tournament.todo_dismissals.filter(key__startswith=_forgotten_key("")).values_list(
            "key", flat=True
        )
    )
    created = []
    for value, _label in League.Type.ordered_choices():
        if value not in present or _forgotten_key(value) in forgotten:
            continue
        label = discipline_label(value)
        if label in existing:
            continue
        created.append(
            JoinLink.create_for(
                tournament,
                created_by=actor,
                label=label,
                seed_discipline=value,
                roles=discipline_roles(tournament, value),
                auto_approve=True,
            )
        )
    return created
