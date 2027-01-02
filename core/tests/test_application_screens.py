"""What the Volunteer applications screens add (#686): the tabs each approver gets, the order of the Declined tab, the way from a veto to its e-mail text and back, a role's
own acceptance text, the approver's panels on a person's page, and the warnings kept with a
decision."""

import json
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import Purpose, acceptance_mails, editable_text
from core.models import RoleAssignment, RoleRequirement
from core.people.applications import record_application
from core.people.approval_models import ApprovalMode
from core.people.comments import add_comment
from core.people.drafts import save_draft
from core.people.models import Person
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    OutboundEmailFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from tests.facets import run_facets
from tests.helpers import decide_data, form_data, make_international, shown_rules

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, person, **data):
    url = _url("application_decide", person.tournament, pk=person.pk)
    return client.post(url, decide_data(person, **data))


def _tabs(page):
    return [tab["label"] for tab in page.context["tabs"]]


def _said(response) -> str:
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


def _the_drafts_tab_counts_the_drafts_for_those_who_manage_volunteers(
    tournament, host_client, client_for
):
    save_draft(tournament, UserFactory(), {"first_name": "Grace"})
    waiting = _url("applications", tournament)
    assert _tabs(host_client.get(waiting)) == [
        "Drafts (1)",
        "To vet",
        "Waiting list",
        "Accepted",
        "Not accepted",
        "Withdrawn",
        "Form",
        "Settings",
    ]
    # A committee sees only who waits for it and who is accepted.
    committee = client_for("soccer.committee")
    assert _tabs(committee.get(waiting)) == ["Waiting", "Accepted"]


def _the_rejected_tab_puts_open_rejection_notices_first_and_skipped_ones_on_top(
    tournament, host_client
):
    people = {
        name: make_applicant(tournament=tournament, last_name=name)
        for name in ("Sent", "Pending", "Skipped")
    }
    for person in people.values():
        _decide(host_client, person, decision="decline")

    def editor(name, **data):
        url = _url("application_rejection", tournament, pk=people[name].pk)
        host_client.post(url, {**form_data(host_client.get(url).content.decode(), url), **data})

    editor("Sent", action="send", subject="Sorry", body="<p>No</p>")
    editor("Skipped", action="skip")
    rows = host_client.get(_url("applications_declined", tournament)).context["people"]
    assert [row.last_name for row in rows] == ["Skipped", "Pending", "Sent"]
    assert [row.rejection_notice is not None for row in rows] == [True, True, False]


def _a_veto_leads_to_the_rejection_text_and_then_back_to_where_it_was_given(
    tournament, host_client
):
    person = make_applicant(tournament=tournament)
    accepted = _url("applications_approved", tournament)
    response = _decide(host_client, person, decision="decline", next=accepted)
    editor = _url("application_rejection", tournament, pk=person.pk)
    assert response["Location"].startswith(editor)

    page = host_client.get(response["Location"])
    _language, subject, body = editable_text(person, Purpose.REJECTED)
    assert (page.context["subject"], page.context["body"]) == (subject, body)
    done = host_client.post(editor, {**form_data(page.content.decode(), editor), "action": "skip"})
    assert done["Location"] == accepted


def _a_rejection_e_mail_opened_for_an_earlier_veto_is_neither_sent_nor_skipped(
    tournament, host_client, client_for
):
    person = make_applicant(tournament=tournament)
    editor = _url("application_rejection", tournament, pk=person.pk)
    _decide(host_client, person, decision="decline")
    page = host_client.get(editor)
    stale = {
        **form_data(page.content.decode(), editor),
        "subject": page.context["subject"],
        "body": page.context["body"],
    }
    # Meanwhile the veto is lifted and the committee vetoes again: a new e-mail, theirs to write.
    _decide(host_client, person, decision="lift")
    _decide(client_for("host"), person, decision="decline")

    for action in ("send", "skip"):  # each from a client with no messages left over
        said = _said(client_for("host").post(editor, {**stale, "action": action}))
        assert "changed while your page was open, so nothing was done" in said
    assert not OutboundEmail.objects.filter(to_email=person.email).exists()
    latest = person.application_decisions.latest("id")
    assert latest.notice_state == latest.NoticeState.PENDING


def _a_rules_form_from_before_another_organizer_saved_saves_nothing(
    tournament, host_client, client_for
):
    settings = _url("applications_settings", tournament)
    rules = _url("applications_rules", tournament)
    stale = shown_rules(host_client.get(settings))
    other = client_for("host")
    shown = shown_rules(other.get(settings))
    other.post(rules, {**shown, "approval_mode": ApprovalMode.INTERNATIONAL})
    tournament.refresh_from_db()
    assert tournament.approval_mode == ApprovalMode.INTERNATIONAL
    days = tournament.draft_reminder_days or 7

    refused = host_client.post(rules, {**stale, "draft_reminder_days": days + 1})
    assert refused.status_code == 409 and refused.context["form"].stale
    tournament.refresh_from_db()
    assert tournament.approval_mode == ApprovalMode.INTERNATIONAL
    assert tournament.draft_reminder_days != days + 1


def _a_roles_own_acceptance_text_is_set_in_the_role_editor_and_sent(tournament, host_client):
    helper = RoleFactory(tournament=tournament, name="Helper")
    url = _url("role_edit", tournament, pk=helper.pk)
    form = host_client.get(url).context["form"]
    kept = {name: "" if form[name].value() is None else form[name].value() for name in form.fields}

    own = {"acceptance_subject": "Welcome, helper", "acceptance_body": "<p>Bring gloves</p>"}
    assert host_client.post(url, {**kept, **own}).status_code == 302
    helper.refresh_from_db()
    assert helper.acceptance_template.subject == "Welcome, helper"
    person = make_applicant(tournament=tournament)
    _welcome, mail = acceptance_mails(person, [helper], group="Rescue Line")
    assert (mail.subject, mail.html_body) == ("Welcome, helper", "<p>Bring gloves</p>")
    # The editor shows the text again.
    assert host_client.get(url).context["form"]["acceptance_subject"].value() == "Welcome, helper"

    # Half a text is refused; emptied, the role sends the general text again.
    half = host_client.post(url, {**kept, "acceptance_subject": "Only a subject"})
    assert half.context["form"].errors
    # The saved text is part of the page's token: empty it from a page opened after that save.
    kept["token"] = host_client.get(url).context["form"]["token"].value()
    assert host_client.post(url, kept).status_code == 302
    helper.refresh_from_db()
    assert helper.acceptance_template is None
    assert not MailTemplate.objects.filter(tournament=tournament, name="Role: Helper").exists()
    (mail,) = acceptance_mails(person, [helper], group="Rescue Line")
    assert "Helper" in mail.html_body


def _a_persons_page_shows_an_approver_the_decisions_of_someone_who_applied(tournament, host_client):
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, decision="decline")
    page = host_client.get(_url("person_edit", tournament, pk=person.pk)).context
    [decision] = page["approval"]["decisions"]
    assert decision.what == "Not accepted. Email not sent yet."
    shown = page["object"]
    assert shown.can_lift and page["approval"]["open_notice"]
    assert not shown.can_approve and not shown.can_veto

    added = PersonFactory(tournament=tournament)  # added by an organizer: never applied
    assert "approval" not in host_client.get(_url("person_edit", tournament, pk=added.pk)).context


def _the_warnings_shown_when_accepting_are_kept_with_the_decision(tournament, host_client):
    helper = RoleFactory(tournament=tournament, name="Helper")
    age = tournament.qualifications.get(name="Age")
    RoleRequirement.objects.create(role=helper, qualification=age, minimum="18")
    person = record_application(
        tournament, UserFactory(), first_name="Ada", last_name="Young", wishes=[helper]
    )
    person.age = 15
    person.save(update_fields=["age"])
    [row] = host_client.get(_url("applications", tournament)).context["people"]
    shown = row.role_warnings
    assert len(shown) == 1 and "15" in shown[0]

    _decide(host_client, person, decision="approve", roles=[helper.pk], roles_shown="1")
    [decision] = person.application_decisions.all()
    assert decision.warnings == shown
    # The warnings quote the age, so the audit trail masks them as it masks the age.
    # Only the warnings are searched for the age: ids and times elsewhere may hold "15" too.
    entries = LogEntry.objects.get_for_object(decision)
    assert entries
    for entry in entries:
        unchanged = (entry.additional_data or {}).get("unchanged") or {}
        for warnings in (entry.changes.get("warnings"), unchanged.get("warnings")):
            assert "15" not in json.dumps(warnings)
        logged = json.dumps([entry.changes, entry.additional_data], ensure_ascii=False)
        assert shown[0] not in logged
    export = host_client.get(_url("activity_csv", tournament))
    assert shown[0] not in b"".join(export.streaming_content).decode()


def _rules(client, tournament, **data):
    """The rules form posted as the Settings tab shows it now, with ``data`` changed."""
    page = client.get(_url("applications_settings", tournament))
    return client.post(_url("applications_rules", tournament), {**shown_rules(page), **data})


def _the_reminder_refuses_zero_and_empty_is_off(tournament, host_client):
    posted = {"draft_reminder_days": 7}
    _rules(host_client, tournament, **posted)
    response = _rules(host_client, tournament, draft_reminder_days=0)
    said = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert said.count("greater than or equal to 1") == 1
    tournament.refresh_from_db()
    assert tournament.draft_reminder_days == 7

    _rules(host_client, tournament, **{**posted, "draft_reminder_days": ""})
    tournament.refresh_from_db()
    assert tournament.draft_reminder_days is None


def _the_email_step_stays_while_an_acceptance_email_waits(tournament, host_client):
    make_international(tournament)
    person = make_applicant(tournament=tournament, chosen_at=timezone.now())
    response = _rules(host_client, tournament, preset="basic")
    [said] = [str(message) for message in get_messages(response.wsgi_request)]
    assert f'<a href="{_url("applications_emails", tournament)}">' in said
    steps = ("committees_accept", "loc_decides", "acceptance_email_step")
    tournament.refresh_from_db()
    assert [getattr(tournament, step) for step in steps] == [True] * 3
    person.chosen_at = None
    person.save()
    for preset, on in (("basic", False), ("international", True)):
        _rules(host_client, tournament, preset=preset)
        tournament.refresh_from_db()
        assert [getattr(tournament, step) for step in steps] == [on] * 3
        assert tournament.approval_mode == ApprovalMode.INTERNATIONAL  # a setting of its own
    # Becoming international brings the steps, unless the same save sets one of them.
    for picked, on in (({}, [True] * 3), ({"loc_decides": "on"}, [False, True, False])):
        _rules(host_client, tournament, preset="basic")
        _rules(host_client, tournament, approval_mode=ApprovalMode.REGULAR)
        _rules(host_client, tournament, approval_mode=ApprovalMode.INTERNATIONAL, **picked)
        tournament.refresh_from_db()
        assert [getattr(tournament, step) for step in steps] == on


def _the_committees_step_stays_while_an_application_is_with_one(tournament, host_client):
    tournament.committees_accept = True
    tournament.save()
    league = LeagueFactory(tournament=tournament)
    person = make_applicant(tournament=tournament, group_league=league)
    response = _rules(host_client, tournament, committees_accept="")
    [said] = [str(message) for message in get_messages(response.wsgi_request)]
    assert f'<a href="{_url("applications_committee", tournament)}">' in said
    tournament.refresh_from_db()
    assert tournament.committees_accept
    person.group_league = None
    person.save()
    _rules(host_client, tournament, committees_accept="")
    tournament.refresh_from_db()
    assert not tournament.committees_accept


def _a_tab_reads_as_much_for_three_rows_as_for_one(tournament, host, host_client, client_for):
    tab = "applications_waitlist"
    """Each row's comments load for all the rows at once."""
    make_international(tournament)
    staff = staff_snapshot(host, tournament)

    def add_row():
        person = make_applicant(tournament=tournament, status=Person.Status.WAITLISTED)
        add_comment(person, host, staff, "Met them at the regional")

    def cost():
        with CaptureQueriesContext(connection) as run:
            rows = host_client.get(_url(tab, tournament)).context["people"]
        assert all(row.comment_list for row in rows)
        return len(rows), len(run)

    add_row()
    cost()  # the first request warms the caches
    rows, one = cost()
    add_row()
    assert cost() == (rows + 1, one)


def _the_mail_sent_to_volunteers_says_which_kind_each_is(tournament, host_client):
    for purpose in (MailTemplate.Purpose.APPLICATION_RECEIVED, MailTemplate.Purpose.ROLE_ASSIGNED):
        OutboundEmailFactory(
            tournament=tournament, team=None, types=[OutboundEmail.Kind.VOLUNTEER, purpose]
        )
    html = host_client.get(_url("applications_mail", tournament)).content.decode()
    kinds = re.findall(r'<td data-label="Kind">([^<]*)</td>', html)
    assert kinds == ["Your role", "Application received"]


def _an_acceptance_gives_the_roles_posted_and_no_other(tournament, host_client):
    helper = RoleFactory(tournament=tournament, name="Helper")
    runner = RoleFactory(tournament=tournament, name="Runner")
    person = record_application(
        tournament, UserFactory(), first_name="Ada", last_name="Waiting", wishes=[helper]
    )
    # The person's page opens the same dialog; it asks for the group, and roles come later.
    page = host_client.get(_url("person_edit", tournament, pk=person.pk)).content.decode()
    assert f'data-open-dialog="accept-{person.pk}"' in page
    dialog = page.split(f'id="accept-{person.pk}"', 1)[1].split("</dialog>", 1)[0]
    assert 'name="group"' in dialog and 'name="roles"' not in dialog

    _decide(host_client, person, decision="approve", roles=[runner.pk], roles_shown="1")
    assert [given.role for given in RoleAssignment.objects.filter(person=person)] == [runner]

    other = record_application(
        tournament, UserFactory(), first_name="Bo", last_name="Waiting", wishes=[helper]
    )
    _decide(host_client, other, decision="approve", roles_shown="1")
    other.refresh_from_db()
    assert other.status == Person.Status.APPROVED
    assert not RoleAssignment.objects.filter(person=other).exists()


def _a_group_action_naming_no_group_by_number_is_refused(tournament, host_client):
    groups = _url("applications_groups", tournament)
    for data in (
        {"action": "add", "group": "x"},
        {"action": "remove", "member": "1 OR 1"},
        {"action": "delete", "group": "²"},  # a digit to str.isdigit(), not to int()
    ):
        assert host_client.post(groups, data).status_code == 400


def _the_rules_form_refuses_zero_and_a_stale_page(tournament, host_client, client_for):
    _the_reminder_refuses_zero_and_empty_is_off(tournament, host_client)
    _a_rules_form_from_before_another_organizer_saved_saves_nothing(
        tournament, host_client, client_for
    )
    _the_email_step_stays_while_an_acceptance_email_waits(tournament, host_client)


def test_the_application_screens(tournament, host, host_client, client_for):
    """The screens of one tournament, each a facet that rolls back."""
    run_facets(
        locals(),
        _the_drafts_tab_counts_the_drafts_for_those_who_manage_volunteers,
        _the_rejected_tab_puts_open_rejection_notices_first_and_skipped_ones_on_top,
        _a_veto_leads_to_the_rejection_text_and_then_back_to_where_it_was_given,
        _a_rejection_e_mail_opened_for_an_earlier_veto_is_neither_sent_nor_skipped,
        _a_roles_own_acceptance_text_is_set_in_the_role_editor_and_sent,
        _a_persons_page_shows_an_approver_the_decisions_of_someone_who_applied,
        _the_warnings_shown_when_accepting_are_kept_with_the_decision,
        _the_committees_step_stays_while_an_application_is_with_one,
        _a_tab_reads_as_much_for_three_rows_as_for_one,
        _the_mail_sent_to_volunteers_says_which_kind_each_is,
        _an_acceptance_gives_the_roles_posted_and_no_other,
        _a_group_action_naming_no_group_by_number_is_refused,
        _the_rules_form_refuses_zero_and_a_stale_page,
    )
