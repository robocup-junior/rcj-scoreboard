"""Discord and phone on team contacts (#384): consent, masking, purge on archive."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.timezone import now

from core.models import TeamContact, normalize_discord, normalize_phone
from core.teams import contact_retention
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.team_contact_messaging_helpers import _contact, _edit_url, _post
from core.tests.team_contact_messaging_helpers import team as team

pytestmark = pytest.mark.django_db


def _post_for(team, rows):
    return _post(team, rows, name=team.name)


def _new_row(**kwargs):
    return {"kind": "mentor", "email": "m@example.test", **kwargs}


def test_discord_and_phone_are_normalised_and_bad_values_rejected():
    for raw, expected in [
        ("@Foo.Bar", "foo.bar"),
        ("  Zed_9 ", "zed_9"),
        ("name#1234", "name#1234"),
    ]:
        assert normalize_discord(raw, strict=True) == expected
    assert normalize_discord("", strict=True) == ""
    for raw, expected in [
        ("0049 151 234 5678", "+491512345678"),
        ("+49 (151) 234-5678", "+491512345678"),
        ("+421.900.123.456", "+421900123456"),
    ]:
        assert normalize_phone(raw, strict=True) == expected
    for raw in ("x", "foo!"):
        with pytest.raises(Exception, match="Discord"):
            normalize_discord(raw, strict=True)
    for raw in ("0151234", "+0123456789", "+49abc"):
        with pytest.raises(Exception, match="country code"):
            normalize_phone(raw, strict=True)


def test_database_refuses_values_or_keep_without_consent(team):
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="x@example.test", discord_handle="abc")
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="y@example.test", phone="+49151234567")
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="z@example.test", keep_after_archive=True)


def test_form_saves_values_records_consent_once_and_rejects_bad_input(host_client, host, team):
    url = _edit_url(team)
    row = _new_row(discord_handle="@Wolf.Pack", phone="0043 660 1234567", consent="on")
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact = team.contacts.get()
    assert (contact.discord_handle, contact.phone) == ("wolf.pack", "+436601234567")
    assert contact.consent_by == host
    assert contact.consent_source == "registration"
    first = contact.consent_at
    assert first is not None and contact.keep_after_archive is False
    row = {**row, "id": str(contact.pk), "keep_after_archive": "on"}
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.consent_at == first
    assert contact.keep_after_archive is True

    # Values or keep without consent, and invalid values, are refused; nothing is saved.
    other = TeamFactory(league=team.league, name="Other wolves")
    other_url = _edit_url(other)
    response = host_client.post(
        other_url, _post_for(other, [_new_row(discord_handle="late.one", phone="+436601234567")])
    )
    assert response.status_code == 400
    page = response.content.decode()
    assert "Tick the consent box" in page
    # The consent error is tied to its checkbox.
    assert 'aria-describedby="id_contacts-0-consent_errors"' in page
    assert 'id="id_contacts-0-consent_errors"' in page
    response = host_client.post(other_url, _post_for(other, [_new_row(keep_after_archive="on")]))
    assert response.status_code == 400
    row = _new_row(discord_handle="a b", phone="12", consent="on")
    response = host_client.post(other_url, _post_for(other, [row]))
    assert response.status_code == 400
    page = response.content.decode()
    assert "Discord username" in page and "country code" in page
    assert not other.contacts.exists()

    # Unticking consent with values is an error; without them it clears the consent.
    contact = _contact(other, discord_handle="wolf")
    row = {
        "id": str(contact.pk),
        "kind": "member",
        "email": contact.email,
        "discord_handle": "wolf",
    }
    response = host_client.post(other_url, _post_for(other, [row]))
    assert response.status_code == 400
    assert "Remove the Discord handle and phone before withdrawing consent" in (
        response.content.decode()
    )
    row["discord_handle"] = ""
    assert host_client.post(other_url, _post_for(other, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.consent_at is None and contact.consent_source == ""

    # The audit log never holds the values.
    third = TeamFactory(league=team.league, name="Third wolves")
    row = _new_row(discord_handle="secretname", phone="+436601234567", consent="on")
    host_client.post(_edit_url(third), _post_for(third, [row]))
    contact = third.contacts.get()
    row = {**row, "id": str(contact.pk), "discord_handle": "othername", "phone": "+436609999999"}
    host_client.post(_edit_url(third), _post_for(third, [row]))
    row["DELETE"] = "on"
    host_client.post(_edit_url(third), _post_for(third, [row]))
    assert not third.contacts.exists()
    entries = LogEntry.objects.filter(content_type__model="teamcontact")
    assert entries.count() >= 3
    dump = " ".join(f"{e.changes} {e.additional_data} {e.serialized_data}" for e in entries)
    for secret in ("secretname", "othername", "6601234567", "6609999999"):
        assert secret not in dump
    assert "[redacted]" in dump


def test_changing_the_person_resets_consent_and_phone_changes_keep_it(host_client, host, team):
    url = _edit_url(team)
    # A new person: the old consent and keep are cleared.
    contact = _contact(team, "old@example.test", name="Old Mentor", keep_after_archive=True)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New Mentor",
        "email": "new@example.test",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert (contact.email, contact.name) == ("new@example.test", "New Mentor")
    assert contact.consent_at is None and contact.consent_by is None
    assert contact.consent_source == "" and contact.keep_after_archive is False

    # A new person with a phone saves in one go with fresh consent ...
    old = now() - timedelta(days=30)
    contact = _contact(team, "old2@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new2@example.test",
        "phone": "+436609999999",
        "discord_handle": "new.person",
        "consent": "on",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.discord_handle) == (
        "new2@example.test",
        "+436609999999",
        "new.person",
    )
    assert contact.consent_at > old  # recorded again, for the new person
    assert contact.consent_by == host and contact.consent_source == "registration"
    assert contact.keep_after_archive is False

    # ... and is refused without it.
    contact = _contact(team, "old3@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new3@example.test",
        "phone": "+436609999999",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 400
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.consent_at) == (
        "old3@example.test",
        "+436601234567",
        old,
    )

    # A new person can be kept after archive when consent is ticked with it.
    contact = _contact(team, "old4@example.test", name="Old", keep_after_archive=True)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "Old",
        "email": "new4@example.test",
        "consent": "on",
        "keep_after_archive": "on",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.consent_at is not None and contact.keep_after_archive is True

    # Changing only the phone keeps the consent.
    contact = _contact(team, "same@example.test", name="Same", phone="+436601234567")
    before = (contact.consent_at, contact.consent_by_id)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "Same",
        "email": "same@example.test",
        "phone": "+436609999999",
        "consent": "on",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.phone == "+436609999999"
    assert (contact.consent_at, contact.consent_by_id) == before

    # An archived tournament refuses to edit the contact fields.
    contact = _contact(team, "arch@example.test", discord_handle="wolf")
    team.league.tournament.is_archived = True
    team.league.tournament.save()
    row = {
        "id": str(contact.pk),
        "kind": "member",
        "email": contact.email,
        "discord_handle": "changed",
        "consent": "on",
    }
    assert host_client.post(url, _post(team, [row])).status_code == 423
    contact.refresh_from_db()
    assert contact.discord_handle == "wolf"


@pytest.mark.usefixtures("archive_deletes_data")
def test_purge_clears_only_unkept_contacts_leaves_other_tournaments_and_runs_locked(
    tournament, team, host, monkeypatch
):
    plain = _contact(team, "p@example.test", discord_handle="plainname", phone="+436601111111")
    kept = _contact(team, "k@example.test", discord_handle="keptname", keep_after_archive=True)
    consent_only = _contact(team, "c@example.test", consent_at=now())
    empty = _contact(team, "e@example.test")
    other = TeamFactory(league=LeagueFactory(), name="Other")
    theirs = _contact(other, discord_handle="theirs")
    assert contact_retention.purge_unconsented_messaging(tournament, host) == 1
    for contact in (plain, kept, consent_only, empty, theirs):
        contact.refresh_from_db()
    assert (plain.discord_handle, plain.phone, plain.consent_at) == ("", "", None)
    assert consent_only.consent_at is None
    assert (kept.discord_handle, kept.keep_after_archive) == ("keptname", True)
    assert theirs.discord_handle == "theirs"
    entry = LogEntry.objects.filter(object_pk=plain.pk, content_type__model="teamcontact").latest(
        "pk"
    )
    assert entry.actor == host
    assert entry.changes["discord_handle"] == ["[redacted]", ""]
    assert "plainname" not in str(entry.changes) + str(entry.additional_data)

    # Archiving purges under the tournament lock; unarchiving purges nothing.
    _contact(team, "l@example.test", discord_handle="lockname")
    calls = []
    real_lock = contact_retention.lock_tournament
    real_purge = contact_retention.purge_unconsented_messaging
    monkeypatch.setattr(
        contact_retention,
        "lock_tournament",
        lambda *a, **kw: calls.append(("lock", kw)) or real_lock(*a, **kw),
    )
    monkeypatch.setattr(
        contact_retention,
        "purge_unconsented_messaging",
        lambda *a, **kw: calls.append(("purge", {})) or real_purge(*a, **kw),
    )
    with transaction.atomic():
        _, purged = contact_retention.archive_tournament(tournament.pk, actor=host)
    assert purged.contacts == 1
    assert [name for name, _ in calls] == ["lock", "purge"]
    assert calls[0][1] == {"refuse_archived": False}
    _contact(team, "u@example.test", discord_handle="unarchivename")
    with transaction.atomic():
        _, purged = contact_retention.archive_tournament(tournament.pk, actor=host, archived=False)
    assert purged == contact_retention.Purged()
    assert team.contacts.get(email="u@example.test").discord_handle == "unarchivename"


@pytest.mark.usefixtures("archive_deletes_data")
def test_the_archive_page_and_the_admin_toggle_purge_and_unarchive_restores_nothing(
    host_client, admin_client, tournament, team
):
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    _contact(team)
    assert "Archiving deletes the Discord" not in host_client.get(url).content.decode()
    _contact(team, "p@example.test", discord_handle="plainname")
    _contact(team, "k@example.test", phone="+436601111111", keep_after_archive=True)
    body = " ".join(host_client.get(url).content.decode().split())
    assert "Archiving deletes the Discord handles and phone numbers of" in body
    assert "of 1 contact who" in body
    response = host_client.post(url, {"archive": "1"}, follow=True)
    assert "of 1 contact." in response.content.decode()
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert team.contacts.get(email="p@example.test").discord_handle == ""
    assert team.contacts.get(email="k@example.test").phone == "+436601111111"
    host_client.post(url, {"archive": "0"})
    assert team.contacts.get(email="p@example.test").discord_handle == ""

    # The admin's archive toggle purges too.
    _contact(team, "adm@example.test", discord_handle="adminname")
    tournament.refresh_from_db()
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
    response = admin_client.post(
        reverse("admin:core_tournament_change", args=[tournament.pk]), data
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert team.contacts.get(email="adm@example.test").discord_handle == ""


def _admin_contact_data(team, **row):
    return {
        "name": team.name,
        "league": team.league_id,
        "organizations": "[]",
        "regions": "[]",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-MIN_NUM_FORMS": "0",
        "contacts-MAX_NUM_FORMS": "1000",
        "contacts-0-email": "late@example.test",
        "contacts-0-kind": "member",
        **{f"contacts-0-{key}": value for key, value in row.items()},
    }


def test_admin_inline_records_consent_and_checks_its_rows(admin_client, admin_user, team):
    from core.notifications import optin

    url = reverse("admin:core_team_change", args=[team.pk])
    assert admin_client.get(url).status_code == 200
    data = _admin_contact_data(
        team, email="adm@example.test", discord_handle="Adm.In", consent="on"
    )
    response = admin_client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:3000]
    contact = team.contacts.get()
    assert contact.discord_handle == "adm.in"
    assert contact.consent_by == admin_user
    data["contacts-0-email"] = "adm2@example.test"
    data["contacts-0-consent"] = ""
    data["contacts-0-discord_handle"] = "x.y"
    assert admin_client.post(url, data).status_code == 200
    assert team.contacts.count() == 1

    # The same email twice in one team is refused.
    other = TeamFactory(league=team.league, name="Twice")
    twice = _admin_contact_data(other)
    twice.update(
        {
            "contacts-TOTAL_FORMS": "2",
            "contacts-1-email": "Late@Example.test",
            "contacts-1-kind": "mentor",
        }
    )
    other_url = reverse("admin:core_team_change", args=[other.pk])
    response = admin_client.post(other_url, twice)
    assert response.status_code == 200
    assert "Each contact email may appear only once per team." in response.content.decode()
    assert not other.contacts.exists()

    # ... but not on a row that is being deleted.
    third = TeamFactory(league=team.league, name="Deleting")
    kept = _contact(third, "same@example.test")
    data = _admin_contact_data(third, email="same@example.test")
    data.update(
        {
            "contacts-INITIAL_FORMS": "1",
            "contacts-TOTAL_FORMS": "2",
            "contacts-0-id": str(kept.pk),
            "contacts-0-team": str(third.pk),
            "contacts-0-DELETE": "on",
            "contacts-1-email": "same@example.test",
            "contacts-1-kind": "mentor",
        }
    )
    response = admin_client.post(reverse("admin:core_team_change", args=[third.pk]), data)
    assert response.status_code == 302, response.content.decode()[:500]

    # Saving an inline row keeps the schedule email opt-in.
    fourth = TeamFactory(league=team.league, name="Opted in")
    contact = _contact(fourth, "kept@example.test", name="Kept")
    tournament = team.league.tournament
    optin.apply_host_choice(
        tournament, contact.email, notify=True, recorded_by=None, note="test opt-in"
    )
    assert optin.has_active_optin(tournament.pk, contact.email)
    data = _admin_contact_data(fourth, id=str(contact.pk), email=contact.email, name="Kept Renamed")
    data["contacts-0-team"] = str(fourth.pk)
    data["contacts-INITIAL_FORMS"] = "1"
    response = admin_client.post(reverse("admin:core_team_change", args=[fourth.pk]), data)
    assert response.status_code == 302
    assert optin.has_active_optin(tournament.pk, contact.email)


def test_admin_on_an_archived_tournament_refuses_messaging_and_person_changes(
    admin_client, tournament, team
):
    old = _contact(team, "old@example.test", name="Old")
    tournament.is_archived = True
    tournament.save()
    url = reverse("admin:core_team_change", args=[team.pk])
    response = admin_client.post(
        url, _admin_contact_data(team, discord_handle="late.one", consent="on")
    )
    assert response.status_code == 200
    assert "tournament is archived" in response.content.decode()
    assert team.contacts.count() == 1
    assert (
        admin_client.post(
            url, _admin_contact_data(team, phone="+436601234567", consent="on")
        ).status_code
        == 200
    )
    assert team.contacts.count() == 1
    # Contact names still save.
    assert admin_client.post(url, _admin_contact_data(team)).status_code == 302
    assert team.contacts.filter(email="late@example.test").exists()
    # A person change is refused.
    data = _admin_contact_data(team, id=str(old.pk), email="new@example.test", name="New")
    data["contacts-0-team"] = str(team.pk)
    data["contacts-INITIAL_FORMS"] = "1"
    response = admin_client.post(url, data)
    assert response.status_code == 200
    assert "tournament is archived" in response.content.decode()
    old.refresh_from_db()
    assert old.email == "old@example.test"
