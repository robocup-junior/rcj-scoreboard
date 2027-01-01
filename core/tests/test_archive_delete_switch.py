"""The site switch "archiving deletes personal data" (#692, #753; site settings in Django admin):
off, archiving only locks the tournament and drops queued mail; on, it deletes what it always
did. "Delete kept data" deletes later what an archive kept, and no audit entry is rewritten while
the switch is off."""

import json
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.contrib.admin.sites import site
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import log_change, site_entries
from core.admin import TournamentModelAdmin
from core.enquiries import service
from core.enquiries.models import Enquiry
from core.mail.models import MailTemplate
from core.models import (
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
    SiteSettings,
    TeamFollow,
    Tournament,
)
from core.notifications.optin import forget_pending_for_address
from core.people.accommodation_models import AccommodationRequest
from core.people.approval_models import ApplicationDraft
from core.tests.factories import OutboundEmailFactory, PersonFactory, TeamFactory, UserFactory
from core.tests.team_contact_messaging_helpers import _contact

pytestmark = pytest.mark.django_db

VISITOR = "visitor@example.test"


@pytest.fixture
def kept(tournament, league, host):
    """One of everything an archive may delete, and a queued mail it drops."""
    team = TeamFactory(league=league)
    person = PersonFactory(
        tournament=tournament,
        notes="Arrives Friday",
        dietary=["vegan"],
        dietary_note="No nuts",
        symposium_attending=True,
    )
    sent = OutboundEmailFactory(
        tournament=tournament, team=team, to_email=VISITOR, kind="follow_confirm", status="sent"
    )
    return SimpleNamespace(
        enquiry=service.open_enquiry(
            tournament,
            source=Enquiry.Source.FORM,
            from_email="volunteer@example.test",
            subject="Parking",
            body="Where?",
            person=person,
        ),
        volunteer_mail=OutboundEmailFactory(
            tournament=tournament,
            team=None,
            person=person,
            types=[OutboundEmail.Kind.VOLUNTEER, MailTemplate.Purpose.ACCEPTED],
            status=OutboundEmail.Status.SENT,
        ),
        contact=_contact(team, "p@example.test", discord_handle="plainname"),
        person=person,
        draft=ApplicationDraft.objects.create(tournament=tournament, user=UserFactory(), data={}),
        proof=AccommodationRequest.objects.create(person=person, proof_note="Train ticket"),
        follow=TeamFollow.objects.create(tournament=tournament, team=team, email=VISITOR),
        sent=sent,
        entry=log_change(
            sent,
            action=LogEntry.Action.UPDATE,
            actor=host,
            changes={"to_email": [VISITOR, VISITOR]},
        ),
        queued=OutboundEmailFactory(tournament=tournament, team=team, status="queued"),
    )


def _archive_url(tournament):
    return reverse("tournament:archive", kwargs={"slug": tournament.slug})


def _delete_kept_url(tournament):
    return reverse("tournament:archive_delete_kept", kwargs={"slug": tournament.slug})


def _text(response):
    return " ".join(response.content.decode().split())


def _assert_kept(kept):
    kept.contact.refresh_from_db()
    kept.person.refresh_from_db()
    kept.proof.refresh_from_db()
    kept.sent.refresh_from_db()
    assert kept.contact.discord_handle == "plainname"
    assert kept.person.dietary == ["vegan"]
    assert kept.person.dietary_note == "No nuts"
    assert kept.person.symposium_attending
    assert kept.person.notes == "Arrives Friday"
    assert ApplicationDraft.objects.filter(pk=kept.draft.pk).exists()
    assert kept.proof.proof_note == "Train ticket"
    assert TeamFollow.objects.filter(pk=kept.follow.pk).exists()
    assert kept.sent.to_email == VISITOR
    assert Enquiry.objects.filter(pk=kept.enquiry.pk).exists()
    assert OutboundEmail.objects.filter(pk=kept.volunteer_mail.pk).exists()
    assert VISITOR in json.dumps(LogEntry.objects.values().get(pk=kept.entry.pk), default=str)


def _assert_deleted(kept):
    kept.contact.refresh_from_db()
    kept.person.refresh_from_db()
    kept.proof.refresh_from_db()
    kept.sent.refresh_from_db()
    assert kept.contact.discord_handle == ""
    assert kept.person.dietary == []
    assert kept.person.dietary_note == ""
    assert not kept.person.symposium_attending
    assert kept.person.notes == ""
    assert not ApplicationDraft.objects.filter(pk=kept.draft.pk).exists()
    assert kept.proof.proof_note == ""
    assert not TeamFollow.objects.filter(pk=kept.follow.pk).exists()
    assert kept.sent.to_email == ""
    assert not Enquiry.objects.filter(pk=kept.enquiry.pk).exists()
    assert not OutboundEmail.objects.filter(pk=kept.volunteer_mail.pk).exists()
    assert VISITOR not in json.dumps(LogEntry.objects.values().get(pk=kept.entry.pk), default=str)


def _assert_dropped(kept):
    kept.queued.refresh_from_db()
    assert kept.queued.status == "dropped"


def test_with_the_switch_off_an_archive_keeps_everything_until_the_switch_goes_on(
    host_client, tournament, kept
):
    """One archived tournament walks the switch: off keeps and refuses, on offers and deletes."""
    url = _archive_url(tournament)
    page = _text(host_client.get(url))
    assert "Deleting personal data is switched off on this server, so archiving deletes" in page
    assert "It keeps the Discord handles and phone numbers of 1 team contact," in page
    assert (
        "the proof of travel of 1 volunteer, the e-mail addresses of 1 visitor who follows"
        " teams, 1 enquiry from volunteers" in page
    )
    assert "Archiving deletes the Discord" not in page

    response = host_client.post(url, {"archive": "1"}, follow=True)

    assert "Deleting personal data is switched off, so nothing was deleted." in _text(response)
    tournament.refresh_from_db()
    assert tournament.is_archived
    _assert_kept(kept)
    _assert_dropped(kept)
    response = host_client.post(_delete_kept_url(tournament), follow=True)
    assert "nothing was deleted" in _text(response), "delete kept data refuses while off"
    assert "Delete kept data" not in _text(response), "no button while off"
    _assert_kept(kept)

    SiteSettings(archive_deletes_data=True).save()
    page = _text(host_client.get(url))
    assert "Delete kept data" in page
    assert "It still holds the Discord handles and phone numbers of 1 team contact," in page
    response = host_client.post(_delete_kept_url(tournament), follow=True)
    assert "Deleted 1 unsent application draft." in _text(response)
    _assert_deleted(kept)
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert not tournament.archived_without_deletion, "nothing left: the flag goes"

    # The planner's item and recipient state hold addresses too: left alone, they still make
    # "Delete kept data" show, and each address counts once.
    for email in ("one@example.test", "two@example.test"):
        NotifiedItemState.objects.create(tournament=tournament, email=email, item_key="m1")
    NotificationRecipientState.objects.create(
        tournament=tournament, email="one@example.test", baselined_at=timezone.now()
    )
    page = _text(host_client.get(url))
    assert "Delete kept data" in page
    assert "It still holds the schedule-mail records of 2 e-mail addresses." in page
    response = host_client.post(_delete_kept_url(tournament), follow=True)
    assert "Deleted the schedule-mail records of 2 e-mail addresses." in _text(response)
    assert not NotifiedItemState.objects.filter(tournament=tournament).exists()
    assert not NotificationRecipientState.objects.filter(tournament=tournament).exists()
    assert "Delete kept data" not in _text(response), "nothing left to delete: no button"


@pytest.mark.usefixtures("archive_deletes_data")
def test_a_partial_deletion_keeps_the_flag(host_client, tournament, monkeypatch):
    tournament.is_archived = True
    tournament.archived_without_deletion = True
    tournament.save()
    NotifiedItemState.objects.create(tournament=tournament, email=VISITOR, item_key="m1")

    with monkeypatch.context() as patch:
        patch.setattr("core.teams.contact_retention.forget_planner_state", lambda tournament: 0)
        host_client.post(_delete_kept_url(tournament))
    tournament.refresh_from_db()
    assert tournament.archived_without_deletion

    host_client.post(_delete_kept_url(tournament))
    tournament.refresh_from_db()
    assert not tournament.archived_without_deletion


def _admin_archive(admin_client, tournament):
    url = reverse("admin:core_tournament_change", args=[tournament.pk])
    data = {
        "name": tournament.name,
        "slug": tournament.slug,
        "region": tournament.region or "",
        "description": tournament.description,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "has_third_place_match": "on",
        "is_archived": "on",
        "external_ref": "{}",
    }
    response = admin_client.post(url, data, follow=True)
    assert response.status_code == 200
    tournament.refresh_from_db()
    assert tournament.is_archived
    return response


@pytest.mark.usefixtures("archive_deletes_data")
def test_with_the_switch_on_an_archive_deletes_and_a_live_tournament_refuses_to(
    host_client, admin_user, tournament, kept
):
    response = host_client.post(_delete_kept_url(tournament), follow=True)
    assert "Only an archived tournament" in _text(response)
    tournament.refresh_from_db()
    assert not tournament.is_archived
    kept.queued.refresh_from_db()
    assert kept.queued.status == "queued"
    _assert_kept(kept)
    assert "Archiving deletes the Discord handles" in _text(
        host_client.get(_archive_url(tournament))
    )

    host_client.force_login(admin_user)
    response = _admin_archive(host_client, tournament)

    assert "Deleted the e-mail addresses of 1 visitor who followed teams." in _text(response)
    _assert_deleted(kept)
    _assert_dropped(kept)


@pytest.mark.sweep
def test_a_rejoining_visitor_s_deleted_reminder_keeps_no_address_in_the_audit_log(tournament, host):
    for deletes in (False, True):
        SiteSettings(archive_deletes_data=deletes).save()
        queued = OutboundEmailFactory(
            tournament=tournament, to_email=VISITOR, kind="reminder", status="queued"
        )
        entry = log_change(
            queued,
            action=LogEntry.Action.UPDATE,
            actor=host,
            changes={"to_email": [VISITOR, VISITOR]},
        )

        forget_pending_for_address(tournament.pk, VISITOR)

        assert not OutboundEmail.objects.filter(pk=queued.pk).exists(), deletes
        assert VISITOR not in json.dumps(LogEntry.objects.values().get(pk=entry.pk), default=str)


@pytest.mark.sweep
def test_a_site_admin_switches_deleting_in_django_admin_and_each_change_is_logged(
    admin_client, admin_user
):
    add_url = reverse("admin:core_sitesettings_add")
    assert not SiteSettings.deletes_data()

    admin_client.post(add_url, {"archive_deletes_data": "on"})

    assert SiteSettings.deletes_data()
    (entry,) = site_entries().filter(content_type__model="sitesettings")
    assert entry.actor == admin_user
    assert entry.changes_dict["archive_deletes_data"][1] == "True"
    # The one row is changed from now on, never added again.
    assert admin_client.get(add_url).status_code == 403

    admin_client.post(reverse("admin:core_sitesettings_change", args=[entry.object_pk]), {})

    assert not SiteSettings.deletes_data()
    latest = site_entries().filter(content_type__model="sitesettings").first()
    assert latest.action == LogEntry.Action.UPDATE
    assert latest.changes_dict["archive_deletes_data"] == ["True", "False"]


def test_a_stale_django_admin_save_keeps_the_kept_data_flag(tournament):
    stale = Tournament.objects.get(pk=tournament.pk)  # loaded while the tournament was live
    tournament.is_archived = True
    tournament.archived_without_deletion = True
    tournament.save()
    stale.is_archived = True

    TournamentModelAdmin(Tournament, site).save_model(
        None, stale, SimpleNamespace(changed_data=["is_archived"]), change=True
    )

    tournament.refresh_from_db()
    assert tournament.archived_without_deletion
