"""What the Volunteer applications screens add (#686): the tabs each approver gets, the Held
tab, the order of the Declined tab, the way from a veto to its e-mail text and back, a role's
own acceptance text, the approver's panels on a person's page, and the warnings kept with a
decision."""

import json
import re
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import Purpose, acceptance_mails, editable_text
from core.models import RoleAssignment, RoleRequirement
from core.people.applications import record_application
from core.people.approval_models import ApprovalMode, PersonComment
from core.people.comments import add_comment
from core.people.drafts import save_draft
from core.people.models import Person
from core.people.service import permission_role
from core.scopes import staff_snapshot
from core.tests.factories import (
    OutboundEmailFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    group_member,
    make_applicant,
)
from tests.audit_guard import unlogged_writes
from tests.facets import run_facets
from tests.helpers import decide_data, form_data, shown_rules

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
        "Waiting",
        "Waiting list",
        "Accepted",
        "Declined",
        "Form",
        "Settings",
    ]
    # A committee manages its sport's volunteers and sets no tournament rules.
    committee = client_for("soccer.committee")
    assert _tabs(committee.get(waiting)) == [
        "Drafts (1)",
        "Waiting",
        "Waiting list",
        "Accepted",
        "Declined",
    ]


def _an_approval_under_peer_approval_moves_the_application_to_the_held_tab(tournament, host_client):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, decision="hold")
    person.refresh_from_db()
    assert person.status == Person.Status.HELD

    assert host_client.get(_url("applications", tournament)).context["people"] == []
    held = host_client.get(_url("applications_held", tournament))
    [row] = held.context["people"]
    # The row says until when the other side may still veto.
    assert (row.pk, row.hold["until"]) == (person.pk, person.hold_until)
    assert "Held (1)" in _tabs(held)


def _a_hold_with_under_a_minute_left_or_past_its_end_runs_out_soon(tournament, host_client):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    now = timezone.now()
    for name, left in (("Seconds", 30), ("Past", -120), ("Hours", 3 * 3600)):
        person = make_applicant(tournament=tournament, last_name=name)
        _decide(host_client, person, decision="hold")
        with unlogged_writes("test data: the hold is moved to its last minute"):
            Person.objects.filter(pk=person.pk).update(hold_until=now + timedelta(seconds=left))
    page = host_client.get(_url("applications_held", tournament)).content.decode()
    # `timeuntil` says "0 minutes" for both, until the hold check ends the past one.
    assert "0\xa0minutes" not in page and "0 minutes" not in page
    assert page.count("runs out soon") == 2
    assert "in 2\xa0hours" in page


def _in_regular_mode_the_held_tab_is_there_only_while_someone_is_held(tournament, host_client):
    held_url = _url("applications_held", tournament)
    response = host_client.get(held_url)
    assert response.status_code == 302 and response.url == _url("applications", tournament)
    # Held before the tournament left international mode: the tab stays until it is empty.
    make_applicant(tournament=tournament, status=Person.Status.HELD)
    assert "Held (1)" in _tabs(host_client.get(held_url))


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
    listed = host_client.get(_url("applications", tournament)).content.decode()
    assert f'data-confirm="Veto the application from {person.full_name}?' in listed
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
    _decide(client_for("soccer.committee"), person, decision="decline")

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
    hours = tournament.approval_hold_hours

    refused = host_client.post(rules, {**stale, "approval_hold_hours": hours + 1})
    assert refused.status_code == 409 and refused.context["form"].stale
    tournament.refresh_from_db()
    assert (tournament.approval_mode, tournament.approval_hold_hours) == (
        ApprovalMode.INTERNATIONAL,
        hours,
    )


def _a_peer_approval_switch_from_before_another_organizer_saved_saves_nothing(
    tournament, host_client, client_for
):
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    settings = _url("applications_settings", tournament)
    switch = _url("join_link_settings", tournament)
    stale = form_data(host_client.get(settings).content.decode(), switch)
    assert "volunteers_may_decide_requests" in stale
    other = client_for("host")
    unticked = form_data(other.get(settings).content.decode(), switch)
    del unticked["volunteers_may_decide_requests"]
    other.post(switch, unticked)
    tournament.refresh_from_db()
    assert not tournament.volunteers_may_decide_requests

    refused = host_client.post(switch, stale)
    assert refused.status_code == 409
    tournament.refresh_from_db()
    assert not tournament.volunteers_may_decide_requests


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
    (mail,) = acceptance_mails(person, [helper])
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
    (mail,) = acceptance_mails(person, [helper])
    assert mail.subject == f"You have a role at {tournament.name}"


def _a_persons_page_shows_an_approver_the_decisions_of_someone_who_applied(tournament, host_client):
    person = make_applicant(tournament=tournament)
    _decide(host_client, person, decision="decline")
    page = host_client.get(_url("person_edit", tournament, pk=person.pk)).context
    [decision] = page["approval"]["decisions"]
    assert decision.what == "Vetoed. Rejection e-mail not sent yet."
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


def _a_group_member_sees_the_warnings_with_their_values_and_they_are_kept(tournament):
    # The member gives the roles they hold: here the inspector role, which asks an age.
    inspector = permission_role(tournament, "soccer.inspector")
    age = tournament.qualifications.get(name="Age")
    RoleRequirement.objects.create(role=inspector, qualification=age, minimum="18")
    user = group_member(tournament, "local")
    holder = Person.objects.get(tournament=tournament, user=user)
    RoleAssignment.objects.create(person=holder, role=inspector)
    person = record_application(
        tournament, UserFactory(), first_name="Ada", last_name="Young", wishes=[inspector]
    )
    member = Client()
    member.force_login(user)
    [row] = member.get(_url("dashboard", tournament)).context["decidable_requests"]
    shown = row.role_warnings
    assert len(shown) == 1 and "18" in shown[0]

    _decide(member, person, decision="approve", roles=[inspector.pk], roles_shown="1")
    [decision] = person.application_decisions.all()
    assert decision.warnings == shown


def _a_group_member_who_can_give_none_of_the_roles_asked_for_is_told_why(tournament):
    # The group gives no committee role, and this member holds no role to pass on.
    committee = permission_role(tournament, "soccer.committee")
    person = record_application(
        tournament, UserFactory(), first_name="Ada", last_name="Chair", wishes=[committee]
    )
    member = Client()
    member.force_login(group_member(tournament, "local"))
    page = member.get(_url("dashboard", tournament))
    [row] = page.context["decidable_requests"]
    assert row.role_picks == []
    dialog = page.content.decode().split(f'id="accept-{person.pk}"')[1].split("</dialog>")[0]
    assert 'name="roles"' not in dialog and 'class="form-text mt-0 mb-1"' in dialog


def _rules(client, tournament, **data):
    """The rules form posted as the Settings tab shows it now, with ``data`` changed."""
    page = client.get(_url("applications_settings", tournament))
    return client.post(_url("applications_rules", tournament), {**shown_rules(page), **data})


def _choosing_the_international_mode_turns_peer_approval_off(tournament, host_client):
    _rules(host_client, tournament, approval_mode=ApprovalMode.REGULAR)
    tournament.refresh_from_db()
    assert tournament.volunteers_may_decide_requests

    _rules(host_client, tournament, approval_mode=ApprovalMode.INTERNATIONAL)
    tournament.refresh_from_db()
    assert not tournament.volunteers_may_decide_requests

    # Turned on again, it stays on when the rules are saved once more.
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    _rules(host_client, tournament, approval_mode=ApprovalMode.INTERNATIONAL)
    tournament.refresh_from_db()
    assert tournament.volunteers_may_decide_requests


def _the_hold_and_the_reminder_refuse_zero_and_an_empty_reminder_is_off(tournament, host_client):
    posted = {"approval_hold_hours": 48, "draft_reminder_days": 7}
    _rules(host_client, tournament, **posted)
    response = _rules(host_client, tournament, approval_hold_hours=0, draft_reminder_days=0)
    said = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert said.count("greater than or equal to 1") == 2, "both fields refuse zero"
    tournament.refresh_from_db()
    assert (tournament.approval_hold_hours, tournament.draft_reminder_days) == (48, 7)

    _rules(host_client, tournament, **{**posted, "draft_reminder_days": ""})
    tournament.refresh_from_db()
    assert tournament.draft_reminder_days is None


def _a_tab_reads_as_much_for_three_rows_as_for_one(tournament, host, host_client, client_for):
    tab, decision = "applications_held", "hold"
    """Each row's comments and hold step ("Approved by") load for all the rows at once."""
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    decider = client_for("soccer.committee") if decision == "hold" else host_client
    staff = staff_snapshot(host, tournament)

    def add_row():
        person = make_applicant(tournament=tournament)
        add_comment(
            person, host, staff, "Met them at the regional", PersonComment.Visibility.SHARED
        )
        _decide(decider, person, decision=decision)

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
    assert kinds == ["Role assigned", "Application received"]


def _an_acceptance_gives_the_roles_posted_and_no_other(tournament, host_client):
    helper = RoleFactory(tournament=tournament, name="Helper")
    runner = RoleFactory(tournament=tournament, name="Runner")
    person = record_application(
        tournament, UserFactory(), first_name="Ada", last_name="Waiting", wishes=[helper]
    )
    [row] = host_client.get(_url("applications", tournament)).context["people"]
    ticked = {tick.key for tick in row.role_picks if tick.checked}
    # The wish and the tournament's default roles start ticked, another role does not.
    assert str(helper.pk) in ticked and len(ticked) > 1 and str(runner.pk) not in ticked
    # The person's page opens the same role pick.
    page = host_client.get(_url("person_edit", tournament, pk=person.pk)).content.decode()
    assert f'data-open-dialog="accept-{person.pk}"' in page and f'id="accept-{person.pk}"' in page

    # The approver unticks every one of them and ticks one other role.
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


def _an_approval_that_starts_a_hold_picks_the_roles_it_gives_if_the_hold_runs_out(
    tournament, host_client, client_for
):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    helper = RoleFactory(tournament=tournament, name="Helper")
    runner = RoleFactory(tournament=tournament, name="Runner")
    person = make_applicant(tournament=tournament)
    committee = client_for("soccer.committee")
    # The list, the person's page and a committee's dashboard open the same role dialog.
    for page in (
        host_client.get(_url("applications", tournament)),
        host_client.get(_url("person_edit", tournament, pk=person.pk)),
        committee.get(_url("dashboard", tournament)),
    ):
        html = page.content.decode()
        assert "Approve and start hold" in html and "Roles if the hold runs out" in html

    # A hold with no role ticked is refused: it could only run out into an acceptance without one.
    refused = _decide(committee, person, decision="hold", roles_shown="1")
    (message,) = get_messages(refused.wsgi_request)
    assert "Tick at least one role" in str(message)
    person.refresh_from_db()
    assert person.status == Person.Status.APPLIED

    # The ticked roles stay with the approval; nobody is accepted yet, so none is given.
    _decide(committee, person, decision="hold", roles=[runner.pk], roles_shown="1")
    person.refresh_from_db()
    assert person.status == Person.Status.HELD
    assert [step.roles for step in person.application_decisions.all()] == [[runner.pk]]
    assert not RoleAssignment.objects.filter(person=person).exists()

    # The step that accepts picks the roles: the other side confirms in the dialog.
    held = host_client.get(_url("applications_held", tournament)).content.decode()
    assert f'id="accept-{person.pk}"' in held and "Confirm now" in held
    _decide(host_client, person, decision="confirm", roles=[helper.pk], roles_shown="1")
    person.refresh_from_db()
    assert person.status == Person.Status.APPROVED
    assert [given.role for given in RoleAssignment.objects.filter(person=person)] == [helper]


def _a_hold_shows_in_the_held_tab_with_how_long_is_left(tournament, host_client):
    _an_approval_under_peer_approval_moves_the_application_to_the_held_tab(tournament, host_client)
    _a_hold_with_under_a_minute_left_or_past_its_end_runs_out_soon(tournament, host_client)


def _a_group_member_sees_the_warnings_and_is_told_when_no_role_can_be_given(tournament):
    _a_group_member_sees_the_warnings_with_their_values_and_they_are_kept(tournament)
    _a_group_member_who_can_give_none_of_the_roles_asked_for_is_told_why(tournament)


def _the_rules_form_refuses_zero_and_a_stale_page_and_international_turns_peer_approval_off(
    tournament, host_client, client_for
):
    _the_hold_and_the_reminder_refuse_zero_and_an_empty_reminder_is_off(tournament, host_client)
    _a_peer_approval_switch_from_before_another_organizer_saved_saves_nothing(
        tournament, host_client, client_for
    )
    _a_rules_form_from_before_another_organizer_saved_saves_nothing(
        tournament, host_client, client_for
    )
    tournament.refresh_from_db()
    tournament.volunteers_may_decide_requests = True
    tournament.approval_mode = ApprovalMode.REGULAR
    tournament.save(update_fields=["volunteers_may_decide_requests", "approval_mode"])
    _choosing_the_international_mode_turns_peer_approval_off(tournament, host_client)


def test_the_application_screens(tournament, host, host_client, client_for):
    """The screens of one tournament, each a facet that rolls back."""
    run_facets(
        locals(),
        _the_drafts_tab_counts_the_drafts_for_those_who_manage_volunteers,
        _in_regular_mode_the_held_tab_is_there_only_while_someone_is_held,
        _the_rejected_tab_puts_open_rejection_notices_first_and_skipped_ones_on_top,
        _a_veto_leads_to_the_rejection_text_and_then_back_to_where_it_was_given,
        _a_rejection_e_mail_opened_for_an_earlier_veto_is_neither_sent_nor_skipped,
        _a_roles_own_acceptance_text_is_set_in_the_role_editor_and_sent,
        _a_persons_page_shows_an_approver_the_decisions_of_someone_who_applied,
        _the_warnings_shown_when_accepting_are_kept_with_the_decision,
        _a_tab_reads_as_much_for_three_rows_as_for_one,
        _the_mail_sent_to_volunteers_says_which_kind_each_is,
        _an_acceptance_gives_the_roles_posted_and_no_other,
        _a_group_action_naming_no_group_by_number_is_refused,
        _an_approval_that_starts_a_hold_picks_the_roles_it_gives_if_the_hold_runs_out,
        _a_hold_shows_in_the_held_tab_with_how_long_is_left,
        _a_group_member_sees_the_warnings_and_is_told_when_no_role_can_be_given,
        _the_rules_form_refuses_zero_and_a_stale_page_and_international_turns_peer_approval_off,
    )
