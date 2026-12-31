"""Email volunteers (``core.people.messages``): who writes to whom, what the email fills in, the
preview and one send per volunteer, and whose the message templates are."""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.archive import TournamentArchived
from core.mail.models import Mailing, MailTemplate, OutboundEmail
from core.mail.volunteer_texts import volunteer_mail
from core.notifications.outbox import _drop_reason
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember
from core.people.default_roles import may_be_default
from core.people.groups import GroupRights
from core.people.messages import Sent, _rows, quick_groups, reachable, send, written
from core.people.models import Person
from core.people.service import assignable_roles
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    MailTemplateFactory,
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    loc_member,
)
from tests.helpers import make_caller, race, race_writes

pytestmark = pytest.mark.django_db

Status = Person.Status


@pytest.fixture
def event(db):
    return TournamentFactory(approval_mode="international", is_public=True)


@pytest.fixture
def people(event):
    """One volunteer in each place an application can be."""
    rescue = LeagueFactory(tournament=event, league_type="rescue", name="Rescue Line")

    def person(name, status, **values):
        user = UserFactory(email=f"{name.lower()}@x.test")
        return PersonFactory(
            tournament=event, user=user, first_name=name, last_name="Test", status=status, **values
        )

    return {
        "new": person("New", Status.APPLIED),
        "sent": person("Sent", Status.APPLIED, group_league=rescue),
        "chosen": person("Chosen", Status.APPLIED, group_league=rescue, chosen_at=timezone.now()),
        "accepted": person(
            "Accepted",
            Status.APPROVED,
            group_league=rescue,
            league_type="rescue",
            disciplines=["rescue"],
        ),
        # Accepted without a league: a discipline alone passes nobody on to its committee.
        "unplaced": person("Unplaced", Status.APPROVED, disciplines=["rescue"]),
        "listed": person("Listed", Status.WAITLISTED),
        "refused": person("Refused", Status.DECLINED),
        "gone": person("Gone", Status.WITHDRAWN),
    }


def _url(event, name="mail_volunteers", **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": event.slug, **kwargs})


EVERYONE = {"new", "sent", "chosen", "accepted", "unplaced", "listed", "refused", "gone"}


def _caller(role, event):
    if role == "by role":  # a volunteer with a role of the tournament's own that emails volunteers
        person = PersonFactory(tournament=event, user=UserFactory(), status=Status.APPROVED)
        person.assignments.create(role=RoleFactory(tournament=event, emails_volunteers=True))
        return person.user
    return loc_member(event) if role == "loc" else make_caller(role, event)


def _email(people, step, key=None, **values):
    return {
        "to": [person.pk for person in people],
        "subject": "Hello ${first_name}",
        "html_body": "<p>You help in ${league_name}.</p>",
        "key": key or uuid.uuid4(),
        "step": step,
        **values,
    }


@pytest.mark.parametrize(
    ("role", "names"),
    [
        ("host", EVERYONE),
        ("loc", EVERYONE),
        ("rescue.committee", {"sent", "chosen", "accepted"}),
        ("soccer.committee", set()),
        ("by role", {"accepted", "unplaced"}),
    ],
)
def test_who_reaches_whom(event, people, role, names):
    user = _caller(role, event)
    found = reachable(user, event, staff_snapshot(user, event))
    assert {person.pk for person in found} == {people[name].pk for name in names}


def test_an_email_is_checked_then_sent_once_to_each(client, event, people):
    client.force_login(make_caller("rescue.committee", event))
    # The ticks of a list the committee does not reach are left out.
    ticks = client.post(_url(event), {"people": [people["new"].pk, people["accepted"].pk]})
    assert ticks.context["form"]["to"].value() == [people["accepted"].pk]
    [said] = ticks.context["messages"]
    assert str(said) == "1 volunteer left out: you can't email them from here."
    refused = client.post(_url(event), _email([people["new"]], "send"))
    assert refused.status_code == 422 and not mail.outbox

    chosen = [people["accepted"], people["sent"]]
    data = _email(chosen, "preview")
    preview = client.post(_url(event), data)
    assert preview.context["sample"].subject == "Hello Accepted" and not mail.outbox
    # The league someone was sent to is not told before they are accepted.
    assert preview.context["empty_values"]
    for _ in range(2):
        client.post(_url(event), data | {"step": "send"})
    assert {message.to[0] for message in mail.outbox} == {"accepted@x.test", "sent@x.test"}
    assert len(mail.outbox) == 2 and Mailing.objects.count() == 1
    row = OutboundEmail.objects.get(person=people["accepted"])
    assert (row.sport, row.mailing.created_by.email) == (
        "rescue",
        get_user_model().objects.get(pk=client.session["_auth_user_id"]).email,
    )
    assert "Rescue Line" in row.html_body and row.sent_at
    client.post(_url(event), data | {"step": "send", "subject": "Corrected"})
    assert len(mail.outbox) == 4  # another text is another email


def test_someone_not_accepted_is_emailed_alone(client, event, people):
    """By name only: neither with others, nor by the ticks of a list or a group."""
    user = make_caller("host", event)
    client.force_login(user)
    refused, accepted = people["refused"], people["accepted"]
    both = client.post(_url(event), _email([refused, accepted], "send"))
    assert both.status_code == 422 and list(both.context["form"].errors) == ["to"]
    ticks = client.post(_url(event), {"people": [refused.pk, accepted.pk]})
    assert ticks.context["form"]["to"].value() == [accepted.pk]
    groups = both.context["quick_groups"]
    assert not {refused.pk, people["gone"].pk} & {pk for group in groups for pk in group["ids"]}
    data = _email([refused], "preview", html_body="<p>x</p>")
    assert client.post(_url(event), data).context["closed"]
    client.post(_url(event), data | {"step": "send"})
    assert [message.to for message in mail.outbox] == [["refused@x.test"]]


def test_who_may_give_a_role_that_emails_volunteers(event, people):
    role = RoleFactory(tournament=event, emails_volunteers=True)
    assert not may_be_default(role)
    for caller, gives in (("host", True), ("loc", True), ("rescue.committee", False)):
        user = _caller(caller, event)
        rights = GroupRights(user, event, staff_snapshot(user, event))
        league = str(people["accepted"].group_league_id)
        assert (role in rights.givable(league)) is gives
        if caller != "loc":  # it gives roles on the page Groups alone
            assert (role in assignable_roles(user, event)) is gives


def test_a_role_that_emails_volunteers_opens_that_page_alone(client, event):
    client.force_login(_caller("by role", event))
    page = client.get(_url(event))
    assert page.context["nav_email_volunteers"] and not page.context["own_templates"]
    assert f'href="{_url(event, "mail_template_list")}"' not in page.content.decode()
    assert client.get(_url(event, "mail_template_list")).status_code == 403
    assert client.get(_url(event, "mail_outgoing")).status_code == 403


def test_what_outgoing_messages_lists_of_the_emails_to_volunteers(client, event, people):
    """The LOC reads them all; a committee sees that the automatic ones to its league went out."""
    rows = {
        name: volunteer_mail(
            event,
            MailTemplate.Purpose.CHECKIN_TOMORROW,
            reader=people[name],
            applicant=people[name],
        )
        for name in ("accepted", "unplaced", "gone")
    }
    rows["by hand"] = written(people["accepted"], "S", "<p>x</p>")
    for row in rows.values():
        row.status, row.sent_at = "sent", timezone.now()
        row.save()
    waiting = volunteer_mail(
        event,
        MailTemplate.Purpose.CHECKIN_TOMORROW,
        reader=people["sent"],
        applicant=people["sent"],
    )
    waiting.save()
    for role, listed, opened in (
        ("loc", {*rows, "waiting"}, set(rows)),
        ("rescue.committee", {"accepted", "waiting"}, set()),
        ("soccer.committee", set(), set()),
    ):
        client.force_login(_caller(role, event))
        shown = client.get(_url(event, "mail_outgoing")).context
        found = {row.pk: row for row in [*shown["future"], *shown["past"]]}
        names = {row.pk: name for name, row in (rows | {"waiting": waiting}).items()}
        assert {names[pk] for pk in found} == listed, role
        assert not any(row.actions for row in found.values())
        assert {names[pk] for pk, row in found.items() if row.can_open} == opened
        for name, row in rows.items():
            status = client.get(_url(event, "mail_detail", pk=row.pk)).status_code
            assert status == (200 if name in opened else 404), (role, name)


def test_who_failed_is_named_and_gets_it_again(client, event, people, monkeypatch):
    def down(self, messages):
        raise OSError("server down")

    client.force_login(make_caller("host", event))
    data = _email([people["accepted"], people["sent"]], "send")
    with monkeypatch.context() as broken:
        broken.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", down)
        page = client.post(_url(event), data)
    assert page.context["failed"] == [people["accepted"], people["sent"]]
    assert "Accepted Test, Sent Test" in page.content.decode()
    said = client.post(_url(event), data | {"to": [people["sent"].pk]}, follow=True)
    assert [message.to for message in mail.outbox] == [["sent@x.test"]]
    assert [str(m) for m in said.context["messages"]] == ["Email sent to 1 volunteer."]


@pytest.mark.parametrize("status", [Status.WITHDRAWN, Status.DECLINED, None])
def test_who_left_since_gets_no_email(event, people, monkeypatch, status):
    person = people["accepted"]

    def leaves(row):
        if status is None:
            person.delete()
            row.refresh_from_db()
        else:
            person.status = status
            person.save(update_fields=["status"])
        return True

    monkeypatch.setattr("core.people.messages._claim", leaves)
    done = send(
        [person.pk], event, subject="S", html="<p>x</p>", key="k", by=_caller("host", event)
    )
    row = OutboundEmail.objects.get()
    assert (done.sent, done.left_out, row.status, len(mail.outbox)) == (0, 1, "dropped", 0)
    assert _drop_reason(row, timezone.now())  # nor from the notifier


@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("archived", [False, True])
def test_a_send_waits_for_what_happens_to_the_tournament(event, people, archived):
    """Slow: two connections. A second submit at the same time finds the rows of the first."""
    by = _caller("host", event)
    email = {"subject": "S", "html": "<p>x</p>", "key": "k", "by": by}
    ids = [people["accepted"].pk]
    if archived:
        with pytest.raises(TournamentArchived):
            race(event, lambda: send(ids, event, **email))
    else:
        again = race_writes(
            lambda: _rows(ids, event.pk, **email, result=Sent()),
            lambda: send(ids, event, **email),
        )
        assert (again.sent, again.waiting, again.failed) == (0, 1, [])
    assert OutboundEmail.objects.count() == (not archived)


def test_a_committee_reads_what_it_sent_to_its_league_also_from_the_loc(event, people):
    user = _caller("rescue.committee", event)
    group = ApprovalGroup.objects.create(tournament=event, name="LOC", region="KOR")
    ApprovalGroupMember.objects.create(group=group, user=user)
    ids = [people["chosen"].pk, people["new"].pk]
    send(ids, event, subject="S", html="<p>x</p>", key="k", by=user)
    sports = dict(OutboundEmail.objects.values_list("person", "sport"))
    assert sports == {people["chosen"].pk: "rescue", people["new"].pk: ""}


def test_the_preview_warns_of_a_missing_name_and_of_who_is_not_told_yet(client, event, people):
    chosen = people["chosen"]
    chosen.last_name = ""
    chosen.save()
    client.force_login(make_caller("rescue.committee", event))
    data = _email([chosen, people["accepted"]], "preview", html_body="<p>${last_name}</p>")
    shown = client.post(_url(event), data).context
    assert (shown["empty_values"], shown["not_told"]) == ([("their last name", 1)], 1)


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"html_body": "<p>${team_name}</p>"}, "html_body"),
        ({"html_body": '<p><a href="http://localhost:8000/x">x</a></p>'}, "html_body"),
        ({"html_body": "<p> </p>"}, "html_body"),
        ({"subject": "${question}"}, "subject"),
    ],
)
def test_an_email_that_cannot_be_filled_in_is_not_sent(client, event, people, values, field):
    client.force_login(make_caller("host", event))
    response = client.post(_url(event), _email([people["accepted"]], "send", **values))
    assert response.status_code == 422 and list(response.context["form"].errors) == [field]
    assert not mail.outbox


def test_a_name_is_escaped_in_the_message(event, people):
    person = people["accepted"]
    person.first_name = "<b>Kim</b>"
    assert "<b>" not in written(person, "S", "<p>${first_name}</p>").html_body


def test_groups_picked_with_one_click(event, people):
    def groups(user):
        staff = staff_snapshot(user, event)
        rows = quick_groups(user, event, staff, reachable(user, event, staff))
        return {row["label"]: len(row["ids"]) for row in rows}

    seen = groups(make_caller("host", event))
    assert (seen["Accepted"], seen["Waiting for a decision"], seen["Waiting list"]) == (2, 2, 1)
    assert seen["Accepted, not told yet"] == 1
    assert seen["Accepted, no role yet"] == seen["Not registered yet"] == 2
    committee = groups(make_caller("rescue.committee", event))
    assert committee == {
        "Accepted": 1,
        "Accepted, not told yet": 1,
        "Waiting for a decision": 1,
        "Accepted, no role yet": 1,
    }


@pytest.mark.parametrize(
    ("role", "changed", "teams"),
    [
        ("host", {"", "loc", "rescue", "soccer"}, {"", "loc", "rescue", "soccer"}),
        ("loc", {"loc"}, set()),
        ("rescue.committee", {"rescue"}, {"", "rescue"}),
    ],
)
def test_each_group_changes_its_own_templates(client, event, role, changed, teams):
    """Everyone who emails volunteers uses all templates for volunteers; those for teams stay with
    their group."""
    owners = ("", "loc", "rescue", "soccer")
    rows, for_teams = (
        {o: MailTemplateFactory(tournament=event, topic=topic, owner=o) for o in owners}
        for topic in ("accommodation", "teams")
    )
    client.force_login(_caller(role, event))
    page = client.get(_url(event))
    assert set(page.context["template_texts"]) == {str(row.pk) for row in rows.values()}
    for used, templates in ((set(owners), rows), (teams, for_teams)):
        for owner, row in templates.items():
            expected = 404 if owner not in used else 200 if owner in changed else 403
            url = _url(event, "mail_template_edit", pk=row.pk)
            assert client.get(url).status_code == expected


def test_a_template_is_saved_for_the_group_and_listed_by_purpose(client, event):
    client.force_login(loc_member(event))
    url, values = _url(event, "mail_template_save_as"), {"subject": "S", "html_body": "<p>x</p>"}
    headers = {"Accept": "application/json"}
    # The LOC writes to volunteers alone.
    assert client.post(url, {"name": "T", **values}, headers=headers).status_code == 400
    client.post(url, {"name": "Beds", "topic": "accommodation", **values}, headers=headers)
    assert MailTemplate.objects.get(name="Beds").owner == "loc"
    groups = {
        g["key"]: g["templates"]
        for g in client.get(_url(event, "mail_template_list")).context["groups"]
    }
    assert "teams" not in groups and "Beds" in [row.name for row in groups["accommodation"]]


def test_templates_for_teams_and_for_volunteers_are_not_mixed(client, event):
    teams = MailTemplateFactory(tournament=event, name="To teams", topic="teams")
    beds = MailTemplateFactory(tournament=event, name="To volunteers", topic="accommodation")
    client.force_login(make_caller("host", event))
    assert set(client.get(_url(event)).context["template_texts"]) == {str(beds.pk)}
    groups = client.get(_url(event, "mail_compose")).context["template_groups"]
    names = {template.name for group in groups for template in group["templates"]}
    assert teams.name in names and beds.name not in names
