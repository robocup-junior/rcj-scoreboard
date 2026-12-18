"""The access matrix part for people and volunteers: the People pages, roles, applications,
join links, enquiries and the volunteer's own pages."""

from __future__ import annotations

from core.people.approval_models import ApprovalMode
from core.roles import ROLES, Cap
from core.tests.access_matrix_declarations.vocabulary import (
    G_JOIN_CODE,
    G_PUBLIC,
    ONSTAGE,
    RESCUE,
    SOCCER,
    CapabilityRule,
    Outcome,
    Rule,
    holds,
)

CAPABILITIES = {
    "tournament:join_link_create": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_action": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_new": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_edit": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_settings": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_warning_done": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_links": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_approved": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_declined": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_held": CapabilityRule(Cap.STAFF_GRANT, None),
    # Everyone: a sport's committee sees and adds its own sport's people; adding and removing
    # organizers is the POST.
    "tournament:people": CapabilityRule(
        Cap.VOLUNTEERS_MANAGE, None, post=Cap.TOURNAMENT_HOSTS_MANAGE
    ),
    # The PDF of the picked badges: the same rows as the GET (a committee's own sport).
    "tournament:people_badges_pdf": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:person_create": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:people_inline_assign": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    **{
        f"tournament:{name}": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
        for name in (
            "person_delete",
            "application_delete",
            "people_import",
            "people_import_confirm",
            "people_import_template",
            "role_create",
            "role_delete",
            "qualifications",
            "qualification_create",
            "qualification_edit",
            "qualification_delete",
            "past_event_create",
            "past_event_edit",
            "past_event_delete",
            "applications_settings",
        )
    },
    "tournament:applications_rules": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_response_times": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_groups": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_notice": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_notice_mail": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_remind_drafts": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_drafts": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_mail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_mail_detail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    # Enquiries: the list and one enquiry for whoever manages volunteers (which ones they see:
    # core/enquiries/tests/test_access.py); naming the mailbox is the organizers'.
    "tournament:mail_enquiries": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:mail_enquiry_detail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:mail_enquiry_mailbox": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "soccer:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, SOCCER),
    "rescue:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, RESCUE),
    "onstage:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, ONSTAGE),
}

# Capability views that also check the object (a person's page, a role's sport): they are
# pinned by an EXCEPTIONS rule instead.
ANY_OF_CAPS = frozenset({"tournament:person_edit", "tournament:role_edit"})


def _approves_soccer(c, w):
    return Cap.TOURNAMENT_SETTINGS in c.caps(SOCCER) or Cap.VOLUNTEERS_MANAGE in c.caps(SOCCER)


_APPLICATION_DECIDER = Rule(
    lambda c, w: (
        (
            w.tournament.volunteers_may_decide_requests
            and any(ROLES[key].sport == SOCCER for key in c.roles)
        )
        or _approves_soccer(c, w)
    ),
    "organizers, the soccer committee (the world's request offers to referee, so it is a "
    "soccer application) or a volunteer holding a soccer role (Ruling AW); other volunteers "
    "are tested in test_applications.py",
)
_APPLICATION_APPROVER = Rule(
    _approves_soccer,
    "the approvers of the world's soccer application: organizers and the soccer committee. A "
    "volunteer who decides as a peer neither comments nor handles the rejection notice; "
    "approval group members are tested in test_application_comments.py",
)


def _junior_exec(c, w):
    """A junior execs group counts only in international mode (``core.people.role_edit``)."""
    return c.junior_exec and w.tournament.approval_mode == ApprovalMode.INTERNATIONAL


def _manages_some_sport(c, w):
    return (
        c.everything
        or any(holds(c, Cap.VOLUNTEERS_MANAGE, sp) for sp in (SOCCER, RESCUE, ONSTAGE))
        or _junior_exec(c, w)
    )


def _manages_role_sport(c, w):
    sport = w.volunteer_role.sport
    return (
        c.everything
        or (bool(sport) and holds(c, Cap.VOLUNTEERS_MANAGE, sport))
        or _junior_exec(c, w)
    )


EXCEPTIONS: dict[str, Rule] = {
    "tournament:roles": Rule(
        _manages_some_sport,
        "volunteers.manage in some sport: an organizer, or a committee of a sport (the page lists "
        "every role; committees edit only their sport's); and the junior execs in international "
        "mode, which the world's tournament is not in (test_role_rules.py has that case)",
    ),
    "tournament:role_permissions": Rule(
        _manages_some_sport,
        "volunteers.manage in some sport, like the Roles tab beside it",
    ),
    "tournament:role_edit": Rule(
        _manages_role_sport,
        "volunteers.manage in the role's sport: an organizer, or that sport's committee; the "
        "world's role has no sport, so only organizers pass; and the junior execs in "
        "international mode, which the world's tournament is not in",
    ),
    "tournament:application_decide": _APPLICATION_DECIDER,
    "tournament:application_comment": _APPLICATION_APPROVER,
    "tournament:application_rejection": _APPLICATION_APPROVER,
    "tournament:people_peer_roles": Rule(
        lambda c, w: (
            (w.tournament.volunteers_may_decide_requests and any(ROLES[k].sport for k in c.roles))
            or any(
                {Cap.TOURNAMENT_SETTINGS, Cap.VOLUNTEERS_MANAGE} & c.caps(sport)
                for sport in (SOCCER, RESCUE, ONSTAGE)
            )
        ),
        "organizers, a committee, or a volunteer holding a role of a sport (Ruling AW); other "
        "volunteers and the take-back rule are tested in test_volunteer_peers.py",
    ),
    "tournament:volunteer_form": Rule(
        lambda c, w: (
            (w.tournament.is_public and not w.tournament.is_archived)
            or c.referee_linked
            or bool(c.roles)
        ),
        "the tournament is public and not archived, or the caller already is its referee or "
        "holds a role (an approved volunteer keeps their application page when requests are "
        'closed); else a 404 "closed" page for all signed in',
        denied=Outcome.NOT_FOUND,
    ),
    "tournament:person_edit": Rule(
        lambda c, w: Cap.VOLUNTEERS_MANAGE in c.caps(None),
        "volunteers.manage in some sport, then the person must be one of the sports they manage "
        "(the world's person has none: any committee); core/tests/test_person_page.py",
    ),
    "tournament:volunteer_retract": Rule(
        lambda c, w: c.sees(w.tournament.is_public),
        "whoever can see the tournament: it only asks to retract the caller's own application, "
        "if any (a private tournament is a 404 for the rest; core/tests/test_retract.py)",
        denied=Outcome.NOT_FOUND,
    ),
    "tournament:volunteer_data": Rule(
        lambda c, w: c.sees(w.tournament.is_public),
        "whoever can see the tournament, and whoever has a record there whatever its "
        "visibility (a rejected applicant of a private tournament; no caller here has one): it "
        "shows and changes only the caller's own answers, if they have an application (a "
        "private tournament is a 404 for the rest; core/tests/test_consent_pages.py)",
        denied=Outcome.NOT_FOUND,
    ),
    **{
        name: Rule(
            lambda c, w: c.sees(w.tournament.is_public),
            "whoever can see the tournament: the caller's own checklist, and a question of "
            "their own with or without an application (a private tournament is a 404 for the "
            "rest; core/tests/test_volunteer_checklist.py, core/enquiries/tests/test_ask.py)",
            denied=Outcome.NOT_FOUND,
        )
        for name in ("tournament:volunteer_checklist", "tournament:volunteer_ask")
    },
}

GLOBAL = {
    "core:join": G_PUBLIC,  # the code entry form
    "core:join_code": G_JOIN_CODE,
}
