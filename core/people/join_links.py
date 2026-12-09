"""Default join links (P-V1): one "<Discipline> volunteers" link per discipline that has a league.

Created on the first visit of the People step; afterwards every setting of a link
(label, roles, auto-approve, on/off) is the host's to edit. The creation is idempotent by label,
so a link the host turned off or edited is never created again under the same label, and a
deleted default link is not created again at all (:func:`forget_default`).
"""

from __future__ import annotations

from core.models import JoinLink, League, TodoDismissal
from core.people.applications import peer_sports
from core.people.models import Role
from core.people.service import permission_role
from core.roles import ROLES, Sport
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


def shown_join_links(user, tournament, staff) -> list[JoinLink]:
    """The live join links the dashboard's "Invite people" card shows ``user`` (none: no card).

    Only while the host shows the links to members (``show_join_link_to_members``), the
    tournament is not archived and its people do not come from the slot manager (which serves no
    join links). Organizers and admins then see every live link. Staff with a role, linked
    referees (soccer) and volunteers who may decide applications see the links whose roles all
    belong to sports they hold (their roles', their reviewer rows' leagues', soccer for a
    referee, :func:`core.people.applications.peer_sports` for a volunteer), plus links whose roles
    have no sport. A link mixing sports shows only to someone who holds all of them. Nobody
    else: not the public, not other volunteers.
    """
    if (
        not tournament.show_join_link_to_members
        or tournament.uses_slot_manager
        or tournament.is_archived
        or not user.is_authenticated
    ):
        return []
    links = list(tournament.join_links.filter(active=True).prefetch_related("roles__league"))
    if staff.everything:
        return links
    held = _sports_held(user, tournament, staff)
    if held is None:
        return []
    return [link for link in links if _link_sports(link) <= held]


def _sports_held(user, tournament, staff) -> frozenset[str] | None:
    """The sports ``user`` hands join links out for; None when they hold no seat at all."""
    seats = bool(staff.grants or staff.reviewed)
    sports = {ROLES[key].sport.value for key in staff.grants if key in ROLES}
    sports |= staff.reviewed_sports
    if is_linked_referee(user, tournament.slug):
        seats = True
        sports.add(Sport.SOCCER.value)
    peers = peer_sports(user, tournament)
    sports |= peers
    return frozenset(sports) if seats or peers else None


def _link_sports(link) -> frozenset[str]:
    """The sports of the roles ``link`` names (a league role has its league's sport)."""
    return frozenset(
        sport
        for role in link.roles.all()
        if (sport := role.sport or (role.league.league_type if role.league_id else ""))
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
