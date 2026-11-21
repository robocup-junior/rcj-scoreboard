"""Who may decide a volunteer application, and which ones a person may decide (#221, #354).

A waiting application is a ``Person`` with status ``applied``. Hosts decide any. A committee
member decides applications that wish for leagues of their own sport (``Cap.VOLUNTEERS_MANAGE``
in the league), or one that names no league or link discipline. A league-less join application
is scoped to its link disciplines. If the tournament allows it
(``volunteers_may_decide_requests``, on by default), any other approved volunteer of the
tournament, one linked to a login account, may decide too, and likewise every referee of the
tournament when ``referees_may_decide_requests`` (on by default, Q11) is on. Nobody decides
their own application.
"""

from django.utils import timezone

from core.default_roles import (
    HOST_ADDED,
    SELF_ADDED,
    assignable_keys,
    default_roles_for,
    in_role_order,
    role_ticks,
)
from core.models import Tournament
from core.models_people import Person, share_leagues
from core.people import role_names, set_account
from core.roles import Cap, Sport

HOST_OR_COMMITTEE = "host_or_committee"
PEER = "peer"


def decider_kind(user, tournament, staff, applicant) -> str | None:
    """``HOST_OR_COMMITTEE``, ``PEER`` or ``None``: how ``user`` may decide ``applicant``."""
    if not user.is_authenticated or user.pk == applicant.user_id:
        return None
    if Cap.TOURNAMENT_SETTINGS in staff.caps() or _committee_decides(staff, applicant):
        return HOST_OR_COMMITTEE
    if _is_peer(user, tournament):
        return PEER
    return None


def _committee_decides(staff, applicant) -> bool:
    leagues = applicant.wish_leagues()
    if leagues:
        return any(Cap.VOLUNTEERS_MANAGE in staff.caps(league) for league in leagues)
    disciplines = applicant.join_link.join_disciplines if applicant.join_link_id else []
    return any(Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in (disciplines or Sport))


def _is_peer(user, tournament) -> bool:
    """Whether ``user`` decides any application as a fellow volunteer or referee."""
    return (
        tournament.volunteers_may_decide_requests
        and tournament.people.filter(user=user, status=Person.Status.APPROVED).exists()
    ) or (
        tournament.referees_may_decide_requests
        and tournament.referees.filter(
            person__user=user, person__status=Person.Status.APPROVED
        ).exists()
    )


def decidable_count(user, slug, staff) -> int:
    """How many of the tournament's waiting applications ``user`` may decide (the sidebar
    badge): ``decidable_requests`` without building the rows. Keyed by slug so an organizer's
    badge costs one query; an unknown slug counts none."""
    if not user.is_authenticated:
        return 0
    waiting = Person.objects.filter(tournament__slug=slug, status=Person.Status.APPLIED).exclude(
        user=user
    )
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        return waiting.count()
    tournament = Tournament.objects.filter(slug=slug).first()
    if tournament is None:
        return 0
    if _is_peer(user, tournament):
        return waiting.count()
    people = share_leagues(waiting.select_related("join_link"), tournament)
    return sum(_committee_decides(staff, person) for person in people)


def decidable_requests(user, tournament, staff) -> list[Person]:
    """The tournament's waiting applications ``user`` may decide, oldest first."""
    waiting = share_leagues(
        tournament.people.filter(status=Person.Status.APPLIED)
        .select_related("user", "join_link")
        .prefetch_related("join_link__roles")
        .order_by("applied_at", "id"),
        tournament,
    )
    kinds = {r.pk: decider_kind(user, tournament, staff, r) for r in waiting}
    return add_role_ticks(user, tournament, staff, [r for r in waiting if kinds[r.pk]], kinds=kinds)


def add_role_ticks(user, tournament, staff, requests, *, kinds=None) -> list[Person]:
    """Give each request ``role_ticks`` (U007) and ``role_idp``: the roles ``user`` may hand out.

    Pre-ticked: the tournament's default roles that ``user`` may give; a peer approver gets
    none pre-ticked when the tournament switched the default off for peer additions.
    """
    allowed = assignable_keys(user, tournament)
    # Computed once for the whole list, not per request.
    names = role_names(tournament)
    defaults = {
        added_by: [
            role.permission
            for role in default_roles_for(tournament, self_added=added_by == SELF_ADDED)
        ]
        for added_by in (HOST_ADDED, SELF_ADDED)
    }
    for req in requests:
        kind = kinds[req.pk] if kinds else decider_kind(user, tournament, staff, req)
        added_by = SELF_ADDED if kind == PEER else HOST_ADDED
        req.role_ticks = role_ticks(
            tournament,
            user,
            # A request that came through a join link starts from that link's roles (R16).
            ticked=(
                [r.permission for r in req.join_link.roles.all()]
                if req.join_link_id
                else defaults[added_by]
            ),
            added_by=added_by,
            allowed=allowed,
            names=names,
        )
        req.role_idp = f"request-{req.pk}-role"
    return list(requests)


def record_application(
    tournament, user, *, first_name, last_name, leagues, referee, join_link=None, note=""
) -> Person:
    """``user``'s person at ``tournament``, now waiting with this application (``applied``).

    Found by account, then as an unlinked person with their e-mail (linked now), else created.
    ``leagues`` are the leagues they picked: Referee wishes when they offer to referee
    (``referee``, ``Person.offers_to_referee``), else Volunteer wishes. An approved person stays
    approved, with name, decision and ``applied_at`` unchanged: the application only adds to
    their wishes (and an offer to referee or a note, if made). The caller holds the tournament
    lock.
    """
    person = tournament.people.filter(user=user).first()
    email = (user.email or "").strip().lower()
    if person is None and email:
        person = tournament.people.filter(email__iexact=email, user=None).first()
    if person is None:
        # The address may belong to another account's person here: then this one has none.
        taken = bool(email) and tournament.people.filter(email__iexact=email).exists()
        person = Person(
            tournament=tournament,
            user=user,
            email="" if taken else email,
            status=Person.Status.APPLIED,
        )
    if person.status == Person.Status.APPROVED:
        person.add_referee_wishes(leagues, offer=referee)
        person.application_note = note or person.application_note
    else:
        person.first_name, person.last_name = first_name, last_name
        person.status = Person.Status.APPLIED
        person.decided_by = person.decided_at = None
        person.applied_at = timezone.now()
        person.set_referee_wishes(leagues, offer=referee)
        person.application_note = note
    person.join_link = join_link
    person.save()
    set_account(person, user)  # an unlinked person found by their e-mail is linked now
    return person


# -- "What this means right now" (the People approvals box, CONCEPT-3) ----------------

#: One sentence per rule and state. ``{link}`` and ``{roles}`` are filled per join link. The panel
#: embeds this dict as JSON so ``static/js/join_panel.js`` says exactly the same words live.
SENTENCES = {
    "v2v_on": (
        "Volunteers with an account can accept people from the wait list, into the roles they "
        "hold themselves. Organizers and committees always can."
    ),
    "v2v_off": "Only organizers and committee members accept people from the wait list.",
    "referees_on": "Referees can accept people from the wait list too, into the roles they hold.",
    "referees_off": "Referees do not decide requests.",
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
        "Organizers, staff, referees and volunteers see these links and QR codes on the tournament "
        "page, so they can show them to someone who turns up."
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
    "note": "Nobody can apply or join by link right now; organizers add people by hand.",
}


def _role_names(link) -> str:
    return ", ".join(role.label for role in in_role_order(link.roles.all()))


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
    import hashlib

    state = {
        "volunteers_may_decide_requests": tournament.volunteers_may_decide_requests,
        "referees_may_decide_requests": tournament.referees_may_decide_requests,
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
    S = SENTENCES
    lines = [
        S["v2v_on"] if state["volunteers_may_decide_requests"] else S["v2v_off"],
        S["referees_on"] if state["referees_may_decide_requests"] else S["referees_off"],
    ]
    if form_open:
        lines.append(S["form_on"])
    elif state["accept_volunteer_requests"]:
        lines.append(S["form_private"])
    else:
        lines.append(S["form_off"])
    for link in live:
        if link.approves_at_once:
            lines.append(S["link_at_once"].format(link=link.label, roles=_role_names(link)))
        elif link.roles.all():
            lines.append(S["link_waits"].format(link=link.label, roles=_role_names(link)))
        else:
            lines.append(S["link_waits_no_roles"].format(link=link.label))
    if not live:
        lines.append(S["links_none"])
    if state["show_join_link_to_members"]:
        lines.append(S["shown_on"] if live else S["shown_on_no_link"])
    else:
        lines.append(S["shown_off"])

    wait_source = form_open or any(not lk.approves_at_once for lk in live)
    direct_join = state["show_join_link_to_members"] and any(lk.approves_at_once for lk in live)
    warning = note = ""
    if state["volunteers_may_decide_requests"] and not wait_source and not direct_join:
        warning = S["warning"]
        hidden = [lk.label for lk in live if lk.approves_at_once]
        if hidden:  # VOL-3: the link exists but members are not shown it
            warning += " " + S["warning_hidden_link"].format(links=", ".join(hidden))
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
