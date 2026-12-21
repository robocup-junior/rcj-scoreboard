"""Archiving deletes the enquiries of volunteers who did not tick "Retain my data" and the mail
sent to them, after the archive page listed them (#692). Only with the site switch
``archive_deletes_data`` on: the module switches it on, the tests of the switch turned off switch
it back off."""

import importlib
import json
from html import unescape
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import log_change
from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMessage
from core.enquiries.retention import mails_to_delete
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import (
    address,
    grant_mails,
    link_draft_reminders,
    send_claimed,
    volunteer_mail,
)
from core.models import SiteSettings
from core.people.accommodation_models import AccommodationRequest
from core.teams.contact_retention import archive_tournament
from core.tests.factories import (
    OutboundEmailFactory,
    PersonFactory,
    TournamentFactory,
    UserFactory,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("archive_deletes_data")]

Purpose = MailTemplate.Purpose


def _archive_url(tournament):
    return reverse("tournament:archive", kwargs={"slug": tournament.slug})


def _text(response):
    return " ".join(unescape(response.content.decode()).split())


def _ask(tournament, person, subject):
    """A question ``person`` asked signed in. It waits for an answer."""
    return service.open_enquiry(
        tournament,
        source=Enquiry.Source.QUESTION,
        from_email=person.user.email,
        from_name=f"{person.first_name} {person.last_name}",
        subject=subject,
        body=f"{subject}?",
        person=person,
        asker=person.user,
    )


def _volunteer_mail(tournament, to_email, purpose=Purpose.ACCEPTED):
    return OutboundEmailFactory(
        tournament=tournament,
        team=None,
        to_email=to_email,
        subject="You are in",
        types=[OutboundEmail.Kind.VOLUNTEER, purpose],
        status=OutboundEmail.Status.SENT,
    )


@pytest.fixture
def scene(tournament, host):
    """Ada did not tick "Retain my data" and signed in with another address than she applied
    with. Kim ticked it. Kim's sign-in address is the application address of an imported
    record that did not tick it."""
    ada = PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@home.test",
        user=UserFactory(email="ada@work.test"),
    )
    kim = PersonFactory(
        tournament=tournament,
        email="kim@example.test",
        retain_data_at=timezone.now(),
        user=UserFactory(email="kim@work.test"),
    )
    PersonFactory(tournament=tournament, email="kim@work.test")
    waiting = _ask(tournament, ada, "Parking at the venue")
    answered = _ask(tournament, ada, "Where is the hotel")
    service.deliver_reply(service.queue_reply(answered, host, "Next to the hall."))
    kept = _ask(tournament, kim, "Bring my own whistle")
    service.deliver_reply(service.queue_reply(kept, host, "Yes, please."))
    unlinked = service.open_enquiry(
        tournament,
        source=Enquiry.Source.FORM,
        from_email="stranger@example.test",
        subject="Opening hours",
        body="When do you open?",
    )
    other = TournamentFactory()
    elsewhere = _ask(other, PersonFactory(tournament=other, user=UserFactory()), "Other place")
    ada_mail = _volunteer_mail(tournament, "ada@home.test", Purpose.APPLICATION_RECEIVED)
    return SimpleNamespace(
        ada=ada,
        waiting=waiting,
        answered=answered,
        kept=kept,
        unlinked=unlinked,
        elsewhere=elsewhere,
        ada_mail=ada_mail,
        ada_mails=[ada_mail, _volunteer_mail(tournament, "ADA@work.test")],
        staying_mails=[
            *OutboundEmail.objects.filter(to_email="kim@work.test"),  # the reply to Kim
            _volunteer_mail(tournament, "kim@example.test"),
            _volunteer_mail(tournament, "kim@work.test"),
            _volunteer_mail(other, "ada@home.test"),
            # Not volunteer mail: someone wrote to her from the outgoing mail.
            OutboundEmailFactory(tournament=tournament, team=None, to_email="ada@home.test"),
        ],
    )


def test_the_archive_page_lists_what_it_deletes_and_marks_who_waits(host_client, tournament, scene):
    page = host_client.get(_archive_url(tournament)).content.decode()
    text = " ".join(page.split())
    assert (
        "Archiving deletes 2 enquiries from volunteers who didn't tick "
        '"Retain my data". 1 of them still waits for an answer.'
    ) in text
    assert (
        'Archiving deletes 3 e-mails sent to volunteers who didn\'t tick "Retain my data".' in text
    )

    box = page.split('id="archive-enquiry-list"', 1)[1].split("</table>", 1)[0]
    for subject in ("Parking at the venue", "Where is the hotel"):
        assert subject in box
    for subject in ("Bring my own whistle", "Opening hours", "Other place"):
        assert subject not in page
    assert box.count("waits for an answer") == 1
    assert "Ada Lovelace" in box and "ada@work.test" in box
    detail = reverse(
        "tournament:mail_enquiry_detail",
        kwargs={"slug": tournament.slug, "pk": scene.waiting.pk},
    )
    assert f'href="{detail}"' in box


def test_archiving_deletes_them_their_messages_and_the_mail_sent_to_the_volunteer(
    host_client, tournament, scene
):
    response = host_client.post(_archive_url(tournament), {"archive": "1"}, follow=True)

    said = " ".join(m.message for m in response.context["messages"])
    assert 'Deleted 2 enquiries from volunteers who did not tick "Retain my data".' in said
    assert 'Deleted 3 e-mails sent to volunteers who did not tick "Retain my data".' in said
    assert set(Enquiry.objects.all()) == {scene.kept, scene.unlinked, scene.elsewhere}
    gone = [scene.waiting.pk, scene.answered.pk]
    assert not EnquiryMessage.objects.filter(enquiry_id__in=gone).exists()
    assert set(OutboundEmail.objects.all()) == set(scene.staying_mails)


def test_the_log_keeps_its_entries_without_the_subject_or_the_address(
    host_client, host, tournament, scene
):
    # How dropping a mail by hand logs it (core/views/outgoing_mails.py).
    log_change(
        scene.ada_mail,
        action=LogEntry.Action.UPDATE,
        actor=host,
        changes={"status": ["None", "dropped"], "to_email": ["None", "ada@home.test"]},
    )
    host_client.post(_archive_url(tournament), {"archive": "1"})

    asked = LogEntry.objects.filter(
        content_type__model="enquiry", object_id__in=[scene.waiting.pk, scene.answered.pk]
    )
    assert {e.action for e in asked} >= {LogEntry.Action.CREATE, LogEntry.Action.DELETE}
    assert {e.object_repr for e in asked} == {"[redacted]"}
    mailed = LogEntry.objects.filter(content_type__model="outboundemail")
    assert [e.object_repr for e in mailed] == ["[redacted]"]
    messages = LogEntry.objects.filter(content_type__model="enquirymessage")
    logged = json.dumps(
        [(e.object_repr, e.changes_dict, e.additional_data) for e in [*asked, *mailed, *messages]]
    )
    for secret in ("Parking at the venue", "Where is the hotel", "ada@home.test", "ada@work.test"):
        assert secret not in logged
    kept = LogEntry.objects.filter(content_type__model="enquiry", object_id=scene.kept.pk)
    assert {e.object_repr for e in kept} == {"Bring my own whistle"}


@pytest.mark.parametrize("switched_on", [False, True], ids=["switch off", "switch on"])
def test_a_deleted_enquiry_leaves_its_subject_out_of_the_log(tournament, switched_on):
    SiteSettings(archive_deletes_data=switched_on).save()
    enquiry = service.open_enquiry(
        tournament,
        source=Enquiry.Source.FORM,
        from_email="finder@example.test",
        subject="Lost and found",
        body="I left my robot.",
    )
    entries = LogEntry.objects.filter(content_type__model="enquiry", object_id=enquiry.pk)
    assert [e.object_repr for e in entries.all()] == ["Lost and found"]

    enquiry.delete()
    assert [e.object_repr for e in entries.all()] == ["[redacted]", "[redacted]"]


def test_with_deleting_switched_off_archiving_keeps_them_until_delete_kept_data(
    host_client, tournament, scene
):
    SiteSettings(archive_deletes_data=False).save()
    url = _archive_url(tournament)
    keeps = (
        '2 enquiries from volunteers without "Retain my data" and 3 e-mails sent to volunteers'
        ' without "Retain my data".'
    )
    page = host_client.get(url)
    assert "archiving deletes nothing. It keeps " in _text(page)
    assert keeps in _text(page)
    assert 'id="archive-enquiry-list"' not in page.content.decode()

    every_mail = set(OutboundEmail.objects.all())
    host_client.post(url, {"archive": "1"})
    assert Enquiry.objects.count() == 5
    assert set(OutboundEmail.objects.all()) == every_mail
    asked = LogEntry.objects.filter(content_type__model="enquiry", object_id=scene.waiting.pk)
    assert {e.object_repr for e in asked} == {"Parking at the venue"}

    SiteSettings(archive_deletes_data=True).save()
    page = host_client.get(url)
    assert 'id="archive-delete-kept"' in page.content.decode()
    assert keeps in _text(page)
    box = page.content.decode().split('id="archive-enquiry-list"', 1)[1].split("</table>", 1)[0]
    assert box.count("<tr data-enquiry=") == 2
    delete_kept = reverse("tournament:archive_delete_kept", kwargs={"slug": tournament.slug})
    response = host_client.post(delete_kept, follow=True)

    said = " ".join(m.message for m in response.context["messages"])
    assert 'Deleted 2 enquiries from volunteers who did not tick "Retain my data".' in said
    assert set(Enquiry.objects.all()) == {scene.kept, scene.unlinked, scene.elsewhere}
    assert set(OutboundEmail.objects.all()) == set(scene.staying_mails)
    assert {e.object_repr for e in asked.all()} == {"[redacted]"}


def test_archiving_in_the_django_admin_deletes_them_too_and_drops_queued_mail(
    admin_client, tournament, scene
):
    queued = OutboundEmailFactory(tournament=tournament, team=None, to_email="coach@example.test")
    data = {
        "name": tournament.name,
        "slug": tournament.slug,
        "region": tournament.region or "",
        "description": tournament.description,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "is_archived": "on",
        "external_ref": "{}",
    }
    url = reverse("admin:core_tournament_change", args=[tournament.pk])
    assert "their enquiries and the e-mails sent to them" in admin_client.get(url).content.decode()

    response = admin_client.post(url, data, follow=True)
    assert response.redirect_chain, response.content.decode()[:2000]
    said = " ".join(m.message for m in response.context["messages"])
    assert 'Deleted 2 enquiries from volunteers who did not tick "Retain my data".' in said
    assert set(Enquiry.objects.all()) == {scene.kept, scene.unlinked, scene.elsewhere}
    assert not OutboundEmail.objects.filter(pk__in=[m.pk for m in scene.ada_mails]).exists()
    queued.refresh_from_db()
    assert queued.status == "dropped"


def test_a_volunteer_blanked_before_loses_a_later_enquiry_on_the_next_archive(
    host_client, tournament, scene
):
    url = _archive_url(tournament)
    host_client.post(url, {"archive": "1"})
    host_client.post(url, {"archive": "0"})
    scene.ada.refresh_from_db()
    assert scene.ada.email == ""
    later = _ask(tournament, scene.ada, "Coming back next year")
    again = _volunteer_mail(tournament, "ada@work.test", Purpose.ROLE_ASSIGNED)

    host_client.post(url, {"archive": "1"})
    assert not Enquiry.objects.filter(pk=later.pk).exists()
    assert not OutboundEmail.objects.filter(pk=again.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("accepted", [True, False])
def test_an_archive_while_the_reply_goes_out_is_no_error(
    host_client, tournament, monkeypatch, accepted
):
    # The reply is sent outside the tournament lock, so an archive can delete its enquiry and
    # its e-mail row while the e-mail server takes it.
    ada = PersonFactory(tournament=tournament, user=UserFactory())
    enquiry = _ask(tournament, ada, "Parking at the venue")
    deliver = EmailBackend.send_messages

    def archive_meanwhile(backend, messages):
        with transaction.atomic():
            archive_tournament(tournament.pk)
        if not accepted:
            raise OSError("Mail server unavailable")
        return deliver(backend, messages)

    monkeypatch.setattr(EmailBackend, "send_messages", archive_meanwhile)
    url = reverse(
        "tournament:mail_enquiry_detail", kwargs={"slug": tournament.slug, "pk": enquiry.pk}
    )
    response = host_client.post(url, {"action": "reply", "reply-body": "Behind the hall."})

    assert response.status_code == 302
    assert len(mail.outbox) == int(accepted)
    assert not Enquiry.objects.exists()
    assert not OutboundEmail.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("accepted", [True, False])
def test_an_archive_while_volunteer_mail_goes_out_is_no_error(tournament, monkeypatch, accepted):
    PersonFactory(tournament=tournament, email="ada@example.test")
    row = _volunteer_mail(tournament, "ada@example.test")
    row.status = OutboundEmail.Status.SENDING
    row.save(update_fields=["status"])
    deliver = EmailBackend.send_messages

    def archive_meanwhile(backend, messages):
        with transaction.atomic():
            archive_tournament(tournament.pk)
        if not accepted:
            raise OSError("Mail server unavailable")
        return deliver(backend, messages)

    monkeypatch.setattr(EmailBackend, "send_messages", archive_meanwhile)

    assert send_claimed(row) is accepted
    assert not OutboundEmail.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_mail_an_archive_deleted_before_the_send_is_no_error(tournament, settings):
    settings.MAIL_TEST_MODE = True
    row = _volunteer_mail(tournament, "ada@example.test")
    row.status = OutboundEmail.Status.SENDING
    OutboundEmail.objects.filter(pk=row.pk).delete()

    assert send_claimed(row) is False
    assert not OutboundEmail.objects.exists()


def test_mail_sent_before_a_change_of_address_is_deleted_too(tournament):
    ada = PersonFactory(tournament=tournament, email="ada@old.test")
    accepted = volunteer_mail(tournament, Purpose.ACCEPTED, to=address(ada), applicant=ada)
    accepted.save()
    ada.email = "ada@new.test"
    ada.save(update_fields=["email"])
    # The approvers' mail about her names nobody.
    waiting = volunteer_mail(
        tournament, Purpose.APPROVAL_WAITING, to="boss@example.test", applicant=ada
    )
    assert (accepted.person, waiting.person) == (ada, None)

    assert list(mails_to_delete(tournament)) == [accepted]


def test_the_migration_links_earlier_mail_to_its_one_volunteer(tournament):
    ada = PersonFactory(tournament=tournament, email="ada@home.test")
    PersonFactory(tournament=tournament, email="shared@example.test")
    PersonFactory(tournament=tournament, user=UserFactory(email="shared@example.test"))
    by_key = _volunteer_mail(tournament, "elsewhere@example.test", Purpose.NOTICE_CHANGED)
    by_key.dedupe_key = f"notice-changed:{ada.pk}:abc"
    by_key.save(update_fields=["dedupe_key"])
    by_address = _volunteer_mail(tournament, "ADA@home.test")
    shared = _volunteer_mail(tournament, "shared@example.test")
    approvers = _volunteer_mail(tournament, "ada@home.test", Purpose.APPROVAL_WAITING)
    # Kim moved; the old address now belongs to Bob, but the change's key names Kim.
    kim = PersonFactory(tournament=tournament, email="kim@new.test")
    PersonFactory(tournament=tournament, email="kim@old.test")
    booking = AccommodationRequest.objects.create(person=kim)
    by_booking = _volunteer_mail(tournament, "kim@old.test", Purpose.ACCOMMODATION_CONFIRMED)
    by_booking.dedupe_key = f"accommodation-change:{booking.pk}:2026-01-01T00:00:00+00:00"
    by_booking.save(update_fields=["dedupe_key"])
    migration = importlib.import_module("core.migrations.0016_outboundemail_volunteer_person")

    migration.link_volunteer_mail(MigrationExecutor(connection).loader.project_state().apps, None)

    linked = dict(OutboundEmail.objects.values_list("pk", "person_id"))
    assert linked == {
        by_key.pk: ada.pk,
        by_address.pk: ada.pk,
        shared.pk: None,
        approvers.pk: None,
        by_booking.pk: kim.pk,
    }


def test_role_mail_to_a_volunteers_account_and_earlier_draft_reminders_name_them(tournament):
    ada = PersonFactory(tournament=tournament, email="ada@home.test", user=UserFactory())
    reminder = volunteer_mail(
        tournament, Purpose.DRAFT_REMINDER, to=address(ada.user), applicant=ada.user
    )
    reminder.save()
    (granted,) = grant_mails(ada, tournament, [])

    link_draft_reminders(ada)

    reminder.refresh_from_db()
    assert (granted.to_email, granted.person) == (ada.user.email, ada)
    assert reminder.person == ada
