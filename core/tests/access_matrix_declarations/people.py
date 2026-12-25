"""The access matrix part for people and volunteers: the People pages, roles, applications,
join links, enquiries and the volunteer's own pages."""

from __future__ import annotations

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
    junior_exec,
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
    "tournament:applications_waitlist": CapabilityRule(Cap.STAFF_GRANT, None),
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
            "applications_settings",
        )
    },
    "tournament:applications_rules": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_response_times": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_groups": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_form": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_form_preview": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_form_settings": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_form_text": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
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


def _manages_some_sport(c, w):
    return (
        c.everything
        or any(holds(c, Cap.VOLUNTEERS_MANAGE, sp) for sp in (SOCCER, RESCUE, ONSTAGE))
        or junior_exec(c, w)
    )


def _manages_role_sport(c, w):
    sport = w.volunteer_role.sport
    return (
        c.everything
        or (bool(sport) and holds(c, Cap.VOLUNTEERS_MANAGE, sport))
        or junior_exec(c, w)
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
            c.referee_linked
            or (not w.tournament.is_archived and (w.tournament.is_public or bool(c.roles)))
        ),
        "the tournament is public and not archived, or the caller already is its volunteer (who "
        "holds a role is an approved one) or, archived too, its referee; else a "
        '404 "closed" page for all signed in, approved volunteers of an archived one too (M01, '
        "#630); an approved volunteer of a private one keeps their page (test_volunteer_page.py)",
        denied=Outcome.NOT_FOUND,
    ),
    "tournament:person_edit": Rule(
        lambda c, w: Cap.VOLUNTEERS_MANAGE in c.caps(None),
        "volunteers.manage in some sport, then the person must be one of the sports they manage "
        "(the world's person has none: any committee); core/tests/test_person_page.py",
    ),
    **{
        name: Rule(
            lambda c, w: c.sees(w.tournament.is_public),
            "Only the caller's own data. A record also grants access to volunteer_data in a "
            "private tournament after rejection, and so does volunteer_ask "
            "(test_consent_pages.py), which only leads to the contact page. volunteer_retract and volunteer_checklist only lead to "
            "their section of the volunteer page, volunteer_data to that of the profile. Each route's own rules: "
            "core/tests/test_retract.py, core/tests/test_volunteer_checklist.py, "
            "core/enquiries/tests/test_ask.py.",
            denied=Outcome.NOT_FOUND,
        )
        for name in (
            "tournament:volunteer_retract",
            "tournament:volunteer_data",
            "tournament:volunteer_checklist",
            "tournament:volunteer_ask",
        )
    },
}

GLOBAL = {
    "core:volunteer_list": G_PUBLIC,  # with the code entry form
    "core:join": G_PUBLIC,  # redirects to it
    "core:join_code": G_JOIN_CODE,
}
