"""Join links: the default ones, who is shown them, and what the switches and links mean now.

Each discipline that has a league gets one "<Discipline> volunteers" link. It is created on the
first visit of the People step; afterwards every setting of a link (label, roles, auto-approve,
on/off) is the host's to edit. The creation is idempotent by label, so a link the host turned off
or edited is never created again under the same label, and a deleted default link is not created
again at all (:func:`forget_default`).
"""

from __future__ import annotations

import hashlib

from core.models import JoinLink, League, TodoDismissal
from core.models.joining import discipline_label
from core.people.approvers import Approver
from core.people.default_roles import in_role_order
from core.people.models import Role
from core.people.service import permission_role
from core.roles import ROLES, Sport
from core.scopes import is_linked_referee


def discipline_roles(tournament, league_type: str) -> list[Role]:
    """The tournament's permission roles of a discipline that may be a default (never a
    committee role); none for a discipline without."""
    return [
        permission_role(tournament, r.key)
        for r in ROLES.values()
        if r.sport.value == league_type and not r.committee
    ]


def link_sports(link) -> frozenset[str]:
    """The sports of the roles ``link`` names; roles of no sport add none. A link naming several
    sports is shown (the dashboard's Invite people card) only to people who hold all of them, so
    no volunteer who holds one sport can pass it on (:func:`join_summary`)."""
    return frozenset(sport for role in link.roles.all() if (sport := role.decided_by_sport))


def shown_join_links(user, tournament, staff) -> list[JoinLink]:
    """The live join links the dashboard's "Invite people" card shows ``user`` (none: no card).

    Only while the host shows the links to members (``show_join_link_to_members``), the
    tournament is not archived and its people do not come from the slot manager (which serves no
    join links). Organizers and admins then see every live link. Staff with a role, linked
    referees (soccer) and volunteers who may decide applications see the links whose roles all
    belong to sports they hold (their roles', their reviewer rows' leagues', soccer for a
    referee, ``core.people.approvers.Approver.peer_sports`` for a volunteer), plus links whose roles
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
    return [link for link in links if link_sports(link) <= held]


def _sports_held(user, tournament, staff) -> frozenset[str] | None:
    """The sports ``user`` hands join links out for; None when they hold no seat at all."""
    seats = bool(staff.grants or staff.reviewed)
    sports = {ROLES[key].sport.value for key in staff.grants if key in ROLES}
    sports |= staff.reviewed_sports
    if is_linked_referee(user, tournament.slug):
        seats = True
        sports.add(Sport.SOCCER.value)
    peers = Approver(user, tournament, staff).peer_sports
    sports |= peers
    return frozenset(sports) if seats or peers else None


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
    people come from the slot manager: it serves no join links."""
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


# -- "What this means right now" (the box on Join links) ----------------

#: One sentence per rule and state. ``{link}`` and ``{roles}`` are filled per join link.
SENTENCES = {
    "v2v_on": (
        "Volunteers with an account can accept people from the wait list who apply for their own "
        "sport, into the roles of that sport they hold themselves (a referee: soccer). "
        "Organizers and committees always can."
    ),
    "v2v_off": "Only organizers and committee members accept people from the wait list.",
    "form_on": "Anyone can apply on the tournament page; they land on the wait list.",
    "form_private": (
        "The application form is hidden because the tournament is private: nobody can apply "
        "until it is made public."
    ),
    "form_off": "The application form is off: nobody can put themselves on the wait list.",
    "link_at_once": (
        "Whoever opens {link} (link or QR code) is added at once as {roles}. Nobody approves."
    ),
    "link_waits": "Whoever opens {link} lands on the wait list with {roles} pre-ticked.",
    "link_waits_no_roles": (
        "Whoever opens {link} lands on the wait list. It has no roles, so it never adds people "
        "at once and gives them nothing to do."
    ),
    "links_none": "No join link is on.",
    "shown_on": (
        "Organizers see these links as QR codes on the tournament page. Staff, referees and "
        "volunteers who may accept applications see only the links of their own sport (and links "
        "with no sport), so they can show them to someone who turns up."
    ),
    "shown_on_staff": (
        "Organizers see these links as QR codes on the tournament page. Staff and referees see "
        "only the links of their own sport (and links with no sport). Volunteers do not see "
        "any: they cannot accept applications here."
    ),
    "shown_on_no_link": "Members would see the join links on the tournament page, but none is on.",
    "shown_off": "Only organizers see the join links (under People).",
    "warning": (
        "Volunteer-to-volunteer approval is on, but there is nothing for volunteers to approve "
        "and nothing they can show: the application form is off (or the tournament is private) "
        "and no join link is shown to members. Switch on the application form, or switch on a "
        "join link and show it to members."
    ),
    "warning_hidden_link": (
        "A link that adds people at once exists ({links}) but is not shown to members, so "
        "volunteers cannot pass it on; if you distribute it yourself, mark this as done."
    ),
    "warning_limited_links": (
        "Volunteer-to-volunteer approval is on, but nobody can join the wait list. "
        "Volunteers can share these links ({links}) only if they belong to every sport "
        "listed on the link. Switch on the application form or show a join link with one "
        "sport or no sport. If you distribute the links yourself, mark this as done."
    ),
    "note": "Nobody can apply or join by link right now; organizers add people by hand.",
}


def link_role_names(link) -> str:
    """The names of the roles ``link`` gives, in role order."""
    return ", ".join(role.label for role in in_role_order(link.roles.all()))


def _role_fingerprint(link) -> tuple:
    """The link's roles as the to-do key sees them: permission keys (as stored before roles
    existed, so a dismissal survives the cutover), else the role id."""
    return tuple(role.permission or f"role:{role.pk}" for role in in_role_order(link.roles.all()))


def join_summary(tournament, links, **switches) -> dict:
    """The lines, warning and note of the Approvals box for the tournament's current switches,
    or with those of ``switches`` (field name → on) set instead.

    ``links`` are the tournament's join links (deactivated ones are ignored). Returns ``lines``,
    ``warning`` ("" when none), ``note`` and ``dismissed_key``, which changes with every switch or
    link that matters, for the "mark as done" to-do.
    """
    state = {
        "volunteers_may_decide_requests": tournament.volunteers_may_decide_requests,
        "accept_volunteer_requests": tournament.accept_volunteer_requests,
        "is_public": tournament.is_public,
        "is_archived": tournament.is_archived,
        "show_join_link_to_members": tournament.show_join_link_to_members,
        **switches,
    }
    live = [lk for lk in links if lk.active and not lk.is_revoked]
    form_open = (
        state["accept_volunteer_requests"] and state["is_public"] and not state["is_archived"]
    )
    S = SENTENCES
    lines = [
        S["v2v_on"] if state["volunteers_may_decide_requests"] else S["v2v_off"],
    ]
    if form_open:
        lines.append(S["form_on"])
    elif state["accept_volunteer_requests"]:
        lines.append(S["form_private"])
    else:
        lines.append(S["form_off"])
    for link in live:
        if link.approves_at_once:
            lines.append(S["link_at_once"].format(link=link.label, roles=link_role_names(link)))
        elif link.roles.all():
            lines.append(S["link_waits"].format(link=link.label, roles=link_role_names(link)))
        else:
            lines.append(S["link_waits_no_roles"].format(link=link.label))
    if not live:
        lines.append(S["links_none"])
    if state["show_join_link_to_members"]:
        if not live:
            lines.append(S["shown_on_no_link"])
        elif state["volunteers_may_decide_requests"]:
            lines.append(S["shown_on"])
        else:
            lines.append(S["shown_on_staff"])
    else:
        lines.append(S["shown_off"])

    wait_source = form_open or any(not lk.approves_at_once for lk in live)
    direct_join = state["show_join_link_to_members"] and any(
        lk.approves_at_once and len(link_sports(lk)) <= 1 for lk in live
    )
    warning = note = ""
    if state["volunteers_may_decide_requests"] and not wait_source and not direct_join:
        warning = S["warning"]
        at_once = [lk.label for lk in live if lk.approves_at_once]
        if at_once and state["show_join_link_to_members"] and not state["is_archived"]:
            warning = S["warning_limited_links"].format(links=", ".join(at_once))
        elif at_once:
            warning += " " + S["warning_hidden_link"].format(links=", ".join(at_once))
    elif not state["volunteers_may_decide_requests"] and not wait_source and not direct_join:
        note = S["note"]
    fingerprint = repr(
        (
            sorted(state.items()),
            [(lk.pk, lk.label, lk.approves_at_once, _role_fingerprint(lk)) for lk in live],
        )
    )
    digest = hashlib.sha1(fingerprint.encode()).hexdigest()[:12]
    return {
        "lines": lines,
        "warning": warning,
        "note": note,
        "dismissed_key": f"volunteers:direct_join:{digest}",
    }
