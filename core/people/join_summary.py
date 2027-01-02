"""What a tournament's join switches mean right now: the lines, warning and note of the Approvals
box on People."""

import hashlib

from django.utils.translation import gettext, gettext_noop

from core.people.applications import link_sports
from core.people.default_roles import in_role_order
from core.people.names import shown_role_label

#: One sentence per rule and state, in English. ``{link}`` and ``{roles}`` are filled per join
#: link. The panel embeds :func:`sentences` as JSON so ``static/js/join_panel.js`` says exactly the
#: same words live.
SENTENCES = {
    "v2v_on": gettext_noop(
        "Volunteers with an account can accept waiting people who apply for their own "
        "sport, into the roles of that sport they hold themselves (a referee: soccer). "
        "Organizers and committees always can."
    ),
    "v2v_off": gettext_noop("Only organizers and committee members accept waiting people."),
    "form_on": gettext_noop("Anyone can apply on the tournament page; they wait for a decision."),
    "form_private": gettext_noop(
        "The application form is hidden because the tournament is private: nobody can apply "
        "until it is made public."
    ),
    "form_off": gettext_noop(
        "The application form is off: nobody can apply on the tournament page."
    ),
    "link_at_once": gettext_noop(
        "Whoever opens {link} (link or QR code) is added at once as {roles}. Nobody approves."
    ),
    "link_waits": gettext_noop(
        "Whoever opens {link} waits for a decision, with {roles} pre-ticked."
    ),
    "link_waits_no_roles": gettext_noop(
        "Whoever opens {link} waits for a decision. It has no roles, so it never adds people "
        "at once and gives them nothing to do."
    ),
    "links_none": gettext_noop("No join link is on."),
    "shown_on": gettext_noop(
        "Organizers see these links as QR codes on the tournament page. Staff, referees and "
        "volunteers who may accept applications see only the links of their own sport (and links "
        "with no sport), so they can show them to someone who turns up."
    ),
    "shown_on_staff": gettext_noop(
        "Organizers see these links as QR codes on the tournament page. Staff and referees see "
        "only the links of their own sport (and links with no sport). Volunteers do not see "
        "any: they cannot accept applications here."
    ),
    "shown_on_no_link": gettext_noop(
        "Members would see the join links on the tournament page, but none is on."
    ),
    "shown_off": gettext_noop("Only organizers see the join links (under People)."),
    "warning": gettext_noop(
        "Volunteer-to-volunteer approval is on, but there is nothing for volunteers to approve "
        "and nothing they can show: the application form is off (or the tournament is private) "
        "and no join link is shown to members. Switch on the application form, or switch on a "
        "join link and show it to members."
    ),
    "warning_hidden_link": gettext_noop(
        "A link that adds people at once exists ({links}) but is not shown to members, so "
        "volunteers cannot pass it on; if you distribute it yourself, mark this as done."
    ),
    "warning_limited_links": gettext_noop(
        "Volunteer-to-volunteer approval is on, but nobody can apply. "
        "Volunteers can share these links ({links}) only if they belong to every sport "
        "listed on the link. Switch on the application form or show a join link with one "
        "sport or no sport. If you distribute the links yourself, mark this as done."
    ),
    "note": gettext_noop(
        "Nobody can apply or join by link right now; organizers add people by hand."
    ),
}


def sentences() -> dict[str, str]:
    """:data:`SENTENCES` in the reader's language."""
    return {key: gettext(text) for key, text in SENTENCES.items()}


def role_names(link) -> str:
    return ", ".join(
        shown_role_label(role, link.tournament) for role in in_role_order(link.roles.all())
    )


def _role_fingerprint(link) -> tuple:
    """The link's roles as the to-do key sees them: permission keys (as stored before roles
    existed, so a dismissal survives the cutover), else the role id."""
    return tuple(role.permission or f"role:{role.pk}" for role in in_role_order(link.roles.all()))


def join_summary(tournament, links, *, overrides=None) -> dict:
    """The lines, warning and note of the Approvals box for the tournament's current switches.

    ``links`` are the tournament's join links (deactivated ones are ignored). ``overrides`` maps a
    switch name to a value, for a state not saved yet. Returns ``lines``, ``warning`` ("" when
    none), ``note``, ``warning_key`` (changes with every switch or link that matters, for the
    "mark as done" to-do) and ``dismissed_key``.
    """
    state = {
        "volunteers_may_decide_requests": tournament.volunteers_may_decide_requests,
        "accept_volunteer_requests": tournament.accept_volunteer_requests,
        "is_public": tournament.is_public,
        "is_archived": tournament.is_archived,
        "show_join_link_to_members": tournament.show_join_link_to_members,
        **(overrides or {}),
    }
    live = [lk for lk in links if lk.active and not lk.is_revoked]
    form_open = (
        state["accept_volunteer_requests"] and state["is_public"] and not state["is_archived"]
    )
    S = sentences()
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
