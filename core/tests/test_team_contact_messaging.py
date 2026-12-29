"""Discord and phone on team contacts (#384): consent, masking, purge on archive."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import normalize_discord, normalize_phone
from core.tests.factories import TeamFactory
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
