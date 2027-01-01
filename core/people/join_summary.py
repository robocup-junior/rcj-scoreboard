"""What a tournament's join switches mean right now: the lines and note of the Approvals box on
People."""

from core.people.applications import link_sports
from core.people.default_roles import in_role_order

#: One sentence per rule and state. ``{link}`` and ``{roles}`` are filled per join link. The panel
#: embeds this dict as JSON so ``static/js/join_panel.js`` says exactly the same words live.
SENTENCES = {
    "who_decides": "Organizers decide any application.",
    "committees_decide": "A league committee decides those that were sent to it.",
    "loc_decides": "The LOC decides those from its region.",
    "form_on": "Anyone can apply on the tournament page; they wait for a decision.",
    "form_private": (
        "The application form is hidden because the tournament is private: nobody can apply "
        "until it is made public."
    ),
    "form_off": "The application form is off: nobody can apply on the tournament page.",
    "link_at_once": (
        "Whoever opens {link} (link or QR code) is added at once as {roles}. Nobody approves."
    ),
    "link_waits": (
        "Whoever opens {link} waits for a decision. {roles} can be given once they are accepted."
    ),
    "link_waits_no_roles": (
        "Whoever opens {link} waits for a decision. It has no roles, so it never adds people "
        "at once and gives them nothing to do."
    ),
    "links_none": "No join link is on.",
    "shown_on_staff": (
        "Organizers see these links as QR codes on the tournament page. Staff and referees see "
        "only the links of their own league (and links with no league). Volunteers do not see "
        "any."
    ),
    "shown_on_no_link": "Members would see the join links on the tournament page, but none is on.",
    "shown_off": "Only organizers see the join links (under People).",
    "note": "Nobody can apply or join by link right now; organizers add people by hand.",
}


def role_names(link) -> str:
    return ", ".join(role.label for role in in_role_order(link.roles.all()))


def _role_fingerprint(link) -> tuple:
    """The link's roles as the to-do key sees them: permission keys (as stored before roles
    existed, so a dismissal survives the cutover), else the role id."""
    return tuple(role.permission or f"role:{role.pk}" for role in in_role_order(link.roles.all()))


def join_summary(tournament, links, *, overrides=None) -> dict:
    """The lines and note of the Approvals box for the tournament's current switches.

    ``links`` are the tournament's join links (deactivated ones are ignored). ``overrides`` maps a
    switch name to a value, for a state not saved yet.
    """
    state = {
        "accept_volunteer_requests": tournament.accept_volunteer_requests,
        "is_public": tournament.is_public,
        "is_archived": tournament.is_archived,
        "show_join_link_to_members": tournament.show_join_link_to_members,
        "committees_accept": tournament.committees_accept,
        "loc_decides": tournament.loc_decides,
        **(overrides or {}),
    }
    live = [lk for lk in links if lk.active and not lk.is_revoked]
    form_open = (
        state["accept_volunteer_requests"] and state["is_public"] and not state["is_archived"]
    )
    S = SENTENCES
    who = [S["who_decides"]]
    if state["committees_accept"]:
        who.append(S["committees_decide"])
    if state["loc_decides"]:
        who.append(S["loc_decides"])
    lines = [" ".join(who)]
    if form_open:
        lines.append(S["form_on"])
    elif state["accept_volunteer_requests"]:
        lines.append(S["form_private"])
    else:
        lines.append(S["form_off"])
    for link in live:
        if link.approves_at_once:
            lines.append(S["link_at_once"].format(link=link.label, roles=role_names(link)))
        elif link.roles.all():
            lines.append(S["link_waits"].format(link=link.label, roles=role_names(link)))
        else:
            lines.append(S["link_waits_no_roles"].format(link=link.label))
    if not live:
        lines.append(S["links_none"])
    if state["show_join_link_to_members"]:
        if not live:
            lines.append(S["shown_on_no_link"])
        else:
            lines.append(S["shown_on_staff"])
    else:
        lines.append(S["shown_off"])

    wait_source = form_open or any(not lk.approves_at_once for lk in live)
    direct_join = state["show_join_link_to_members"] and any(
        lk.approves_at_once and len(link_sports(lk)) <= 1 for lk in live
    )
    note = "" if wait_source or direct_join else S["note"]
    return {"lines": lines, "note": note}
