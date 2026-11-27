"""Discord and phone on team contacts (#384): consent, masking, purge on archive."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.timezone import now

from core.models import TeamContact, normalize_discord, normalize_phone
from core.teams import contact_retention
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Robo Wolves")


def _contact(team, email="a@example.test", **kwargs):
    if kwargs.get("discord_handle") or kwargs.get("phone") or kwargs.get("keep_after_archive"):
        kwargs.setdefault("consent_at", now())
    return TeamContact.objects.create(team=team, email=email, **kwargs)


def _edit_url(team):
    return reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )


def _post(team, rows, name="Robo Wolves"):
    data = {
        "name": name,
        "contacts-TOTAL_FORMS": str(len(rows)),
        "contacts-INITIAL_FORMS": str(sum("id" in row for row in rows)),
    }
    for i, row in enumerate(rows):
        data |= {f"contacts-{i}-{key}": value for key, value in row.items()}
    return data


def _new_row(**kwargs):
    return {"kind": "mentor", "email": "m@example.test", **kwargs}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("@Foo.Bar", "foo.bar"), ("  Zed_9 ", "zed_9"), ("name#1234", "name#1234"), ("", "")],
)
def test_discord_is_normalised(raw, expected):
    assert normalize_discord(raw, strict=True) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0049 151 234 5678", "+491512345678"),
        ("+49 (151) 234-5678", "+491512345678"),
        ("+421.900.123.456", "+421900123456"),
    ],
)
def test_phone_is_normalised(raw, expected):
    assert normalize_phone(raw, strict=True) == expected


@pytest.mark.parametrize("raw", ["x", "a b", "foo!"])
def test_bad_discord_is_rejected(raw):
    with pytest.raises(Exception, match="Discord"):
        normalize_discord(raw, strict=True)


@pytest.mark.parametrize("raw", ["0151234", "+0123456789", "12345678", "+49abc"])
def test_bad_phone_is_rejected(raw):
    with pytest.raises(Exception, match="country code"):
        normalize_phone(raw, strict=True)


def test_database_refuses_a_handle_without_consent(team):
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="x@example.test", discord_handle="abc")
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="y@example.test", phone="+49151234567")


def test_database_refuses_keep_without_consent(team):
    with pytest.raises(IntegrityError), transaction.atomic():
        TeamContact.objects.create(team=team, email="x@example.test", keep_after_archive=True)


def test_form_saves_values_and_records_consent_once(host_client, host, team):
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


def test_form_rejects_values_without_consent(host_client, team):
    row = _new_row(discord_handle="wolf", phone="+436601234567")
    response = host_client.post(_edit_url(team), _post(team, [row]))
    assert response.status_code == 400
    assert not team.contacts.exists()
    assert "Tick the consent box" in response.content.decode()


def test_form_rejects_keep_without_consent(host_client, team):
    response = host_client.post(_edit_url(team), _post(team, [_new_row(keep_after_archive="on")]))
    assert response.status_code == 400
    assert not team.contacts.exists()


def test_form_rejects_invalid_values(host_client, team):
    row = _new_row(discord_handle="a b", phone="12", consent="on")
    response = host_client.post(_edit_url(team), _post(team, [row]))
    assert response.status_code == 400
    body = response.content.decode()
    assert "Discord username" in body
    assert "country code" in body


def test_unticking_consent_with_values_is_an_error_and_without_clears_it(host_client, team):
    contact = _contact(team, discord_handle="wolf")
    row = {
        "id": str(contact.pk),
        "kind": "member",
        "email": contact.email,
        "discord_handle": "wolf",
    }
    response = host_client.post(_edit_url(team), _post(team, [row]))
    assert response.status_code == 400
    assert "Remove the Discord handle and phone before withdrawing consent" in (
        response.content.decode()
    )
    row["discord_handle"] = ""
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.consent_at is None and contact.consent_source == ""


def test_form_inputs_are_labelled_and_phone_is_tel(host_client, team):
    body = host_client.get(_edit_url(team)).content.decode()
    assert 'type="tel"' in body and 'autocomplete="tel"' in body
    assert "Discord handle (optional)" in body
    assert "admins and referees" in body


def test_audit_log_never_holds_the_values(host_client, team):
    row = _new_row(discord_handle="secretname", phone="+436601234567", consent="on")
    host_client.post(_edit_url(team), _post(team, [row]))
    contact = team.contacts.get()
    row = {**row, "id": str(contact.pk), "discord_handle": "othername", "phone": "+436609999999"}
    host_client.post(_edit_url(team), _post(team, [row]))
    row["DELETE"] = "on"
    host_client.post(_edit_url(team), _post(team, [row]))
    assert not team.contacts.exists()
    entries = LogEntry.objects.filter(content_type__model="teamcontact")
    assert entries.count() >= 3
    dump = " ".join(f"{e.changes} {e.additional_data} {e.serialized_data}" for e in entries)
    for secret in ("secretname", "othername", "6601234567", "6609999999"):
        assert secret not in dump
    assert "[redacted]" in dump


def test_purge_clears_only_unkept_contacts_and_logs_it(tournament, team, host):
    plain = _contact(team, "p@example.test", discord_handle="plainname", phone="+436601111111")
    kept = _contact(team, "k@example.test", discord_handle="keptname", keep_after_archive=True)
    consent_only = _contact(team, "c@example.test", consent_at=now())
    empty = _contact(team, "e@example.test")
    assert contact_retention.purge_unconsented_messaging(tournament, host) == 1
    for contact in (plain, kept, consent_only, empty):
        contact.refresh_from_db()
    assert (plain.discord_handle, plain.phone, plain.consent_at) == ("", "", None)
    assert consent_only.consent_at is None
    assert (kept.discord_handle, kept.keep_after_archive) == ("keptname", True)
    entry = LogEntry.objects.filter(object_pk=plain.pk, content_type__model="teamcontact").latest(
        "pk"
    )
    assert entry.actor == host
    assert entry.changes["discord_handle"] == ["[redacted]", ""]
    assert "plainname" not in str(entry.changes) + str(entry.additional_data)


def test_purge_leaves_other_tournaments_alone(tournament, team):
    other = TeamFactory(league=LeagueFactory(), name="Other")
    theirs = _contact(other, discord_handle="theirs")
    _contact(team, discord_handle="mine")
    assert contact_retention.purge_unconsented_messaging(tournament) == 1
    theirs.refresh_from_db()
    assert theirs.discord_handle == "theirs"


def test_archive_page_purges_counts_and_unarchive_restores_nothing(host_client, tournament, team):
    _contact(team, "p@example.test", discord_handle="plainname")
    _contact(team, "k@example.test", phone="+436601111111", keep_after_archive=True)
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    body = " ".join(host_client.get(url).content.decode().split())
    assert "Archiving deletes the Discord handles and phone numbers of" in body
    assert "of 1 contact who" in body
    response = host_client.post(url, {"archive": "1"}, follow=True)
    assert "of 1 contacts" in response.content.decode()
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert team.contacts.get(email="p@example.test").discord_handle == ""
    assert team.contacts.get(email="k@example.test").phone == "+436601111111"
    host_client.post(url, {"archive": "0"})
    assert team.contacts.get(email="p@example.test").discord_handle == ""


def test_confirm_page_is_quiet_without_data(host_client, tournament, team):
    _contact(team)
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    assert "Archiving deletes the Discord" not in host_client.get(url).content.decode()


def test_archive_purge_runs_under_the_tournament_lock(tournament, team, monkeypatch, host):
    _contact(team, discord_handle="plainname")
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
    assert purged == 1
    assert [name for name, _ in calls] == ["lock", "purge"]
    assert calls[0][1] == {"refuse_archived": False}


def test_unarchive_does_not_purge(tournament, team, host):
    tournament.is_archived = True
    tournament.save()
    _contact(team, discord_handle="plainname")
    with transaction.atomic():
        _, purged = contact_retention.archive_tournament(tournament.pk, actor=host, archived=False)
    assert purged == 0
    assert team.contacts.get().discord_handle == "plainname"


def test_admin_archive_toggle_also_purges(admin_client, tournament, team):
    _contact(team, discord_handle="plainname")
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
    response = admin_client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert team.contacts.get().discord_handle == ""


def test_admin_inline_records_consent(admin_client, admin_user, team):
    url = reverse("admin:core_team_change", args=[team.pk])
    page = admin_client.get(url)
    assert page.status_code == 200
    data = {
        "name": team.name,
        "league": team.league_id,
        "organizations": "[]",
        "regions": "[]",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-MIN_NUM_FORMS": "0",
        "contacts-MAX_NUM_FORMS": "1000",
        "contacts-0-email": "adm@example.test",
        "contacts-0-kind": "member",
        "contacts-0-discord_handle": "Adm.In",
        "contacts-0-consent": "on",
    }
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


def test_archived_tournament_refuses_edit_of_contact_fields(host_client, tournament, team):
    contact = _contact(team, discord_handle="wolf")
    tournament.is_archived = True
    tournament.save()
    row = {
        "id": str(contact.pk),
        "kind": "member",
        "email": contact.email,
        "discord_handle": "changed",
        "consent": "on",
    }
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 423
    contact.refresh_from_db()
    assert contact.discord_handle == "wolf"


def test_changing_the_person_clears_the_old_consent_and_keep(host_client, team):
    contact = _contact(team, "old@example.test", name="Old Mentor", keep_after_archive=True)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New Mentor",
        "email": "new@example.test",
    }
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert (contact.email, contact.name) == ("new@example.test", "New Mentor")
    assert contact.consent_at is None and contact.consent_by is None
    assert contact.consent_source == "" and contact.keep_after_archive is False


def test_changing_the_person_with_a_phone_saves_in_one_go_with_fresh_consent(
    host_client, host, team
):
    old = now() - timedelta(days=30)
    contact = _contact(team, "old@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new@example.test",
        "phone": "+436609999999",
        "discord_handle": "new.person",
        "consent": "on",
    }
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.discord_handle) == (
        "new@example.test",
        "+436609999999",
        "new.person",
    )
    assert contact.consent_at > old  # recorded again, for the new person
    assert contact.consent_by == host and contact.consent_source == "registration"
    assert contact.keep_after_archive is False


def test_changing_the_person_with_a_phone_and_no_new_consent_is_refused(host_client, team):
    old = now() - timedelta(days=30)
    contact = _contact(team, "old@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new@example.test",
        "phone": "+436609999999",
    }
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 400
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.consent_at) == (
        "old@example.test",
        "+436601234567",
        old,
    )


def test_a_new_person_can_be_kept_after_archive_when_consent_is_ticked_with_it(host_client, team):
    contact = _contact(team, "old@example.test", name="Old", keep_after_archive=True)
    row = {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "Old",
        "email": "new@example.test",
        "consent": "on",
        "keep_after_archive": "on",
    }
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.consent_at is not None and contact.keep_after_archive is True


def test_the_contact_editor_arms_the_person_reset_only_for_saved_rows(host_client, team):
    # No DOM runner in the suite: the script reads the row's hidden id, and the page renders one
    # only for a saved contact, so a new row never resets what the host just ticked.
    saved = _contact(team, "old@example.test", name="Old")
    page = host_client.get(_edit_url(team)).content.decode()
    assert "static/js/team_contacts.js" in page
    assert f'name="contacts-0-id" value="{saved.pk}"' in page
    assert 'name="contacts-1-id" value=' not in page  # the empty extra row has no id
    js = (settings.BASE_DIR / "static/js/team_contacts.js").read_text()
    assert "let reset = !isSaved;" in js


def test_a_consent_error_is_tied_to_its_checkbox(host_client, team):
    row = _new_row(discord_handle="late.one")  # a handle with no consent: refused
    response = host_client.post(_edit_url(team), _post(team, [row]))
    assert response.status_code == 400  # the form is shown again with its errors
    page = response.content.decode()
    assert 'aria-describedby="id_contacts-0-consent_errors"' in page
    assert 'id="id_contacts-0-consent_errors"' in page


def test_changing_only_the_phone_keeps_consent(host_client, team):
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
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.phone == "+436609999999"
    assert (contact.consent_at, contact.consent_by_id) == before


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


def test_admin_refuses_contact_messaging_on_an_archived_tournament(admin_client, tournament, team):
    tournament.is_archived = True
    tournament.save()
    url = reverse("admin:core_team_change", args=[team.pk])
    data = _admin_contact_data(team, discord_handle="late.one", consent="on")
    response = admin_client.post(url, data)
    assert response.status_code == 200
    assert "tournament is archived" in response.content.decode()
    assert not team.contacts.exists()
    data = _admin_contact_data(team, phone="+436601234567", consent="on")
    assert admin_client.post(url, data).status_code == 200
    assert not team.contacts.exists()


def test_admin_still_saves_contact_names_on_an_archived_tournament(admin_client, tournament, team):
    tournament.is_archived = True
    tournament.save()
    url = reverse("admin:core_team_change", args=[team.pk])
    response = admin_client.post(url, _admin_contact_data(team))
    assert response.status_code == 302
    assert team.contacts.get().email == "late@example.test"


def test_admin_refuses_a_person_change_on_an_archived_tournament(admin_client, tournament, team):
    contact = _contact(team, "old@example.test", name="Old")
    tournament.is_archived = True
    tournament.save()
    data = _admin_contact_data(team, id=str(contact.pk), email="new@example.test", name="New")
    data["contacts-0-team"] = str(team.pk)
    data["contacts-INITIAL_FORMS"] = "1"
    response = admin_client.post(reverse("admin:core_team_change", args=[team.pk]), data)
    assert response.status_code == 200
    assert "tournament is archived" in response.content.decode()
    contact.refresh_from_db()
    assert contact.email == "old@example.test"


def test_admin_inline_refuses_the_same_email_twice(admin_client, team):
    data = _admin_contact_data(team)
    data.update(
        {
            "contacts-TOTAL_FORMS": "2",
            "contacts-1-email": "Late@Example.test",
            "contacts-1-kind": "mentor",
        }
    )
    url = reverse("admin:core_team_change", args=[team.pk])
    response = admin_client.post(url, data)
    assert response.status_code == 200
    assert "Each contact email may appear only once per team." in response.content.decode()
    assert not team.contacts.exists()


def test_admin_inline_allows_a_duplicate_on_a_row_that_is_being_deleted(admin_client, team):
    kept = _contact(team, "same@example.test")
    data = _admin_contact_data(team, email="same@example.test")
    data.update(
        {
            "contacts-INITIAL_FORMS": "1",
            "contacts-TOTAL_FORMS": "2",
            "contacts-0-id": str(kept.pk),
            "contacts-0-team": str(team.pk),
            "contacts-0-DELETE": "on",
            "contacts-1-email": "same@example.test",
            "contacts-1-kind": "mentor",
        }
    )
    url = reverse("admin:core_team_change", args=[team.pk])
    response = admin_client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:500]


def test_admin_inline_save_keeps_the_schedule_email_opt_in(admin_client, team):
    from core.notifications import optin

    contact = _contact(team, "kept@example.test", name="Kept")
    tournament = team.league.tournament
    optin.apply_host_choice(
        tournament, contact.email, notify=True, recorded_by=None, note="test opt-in"
    )
    assert optin.has_active_optin(tournament.pk, contact.email)
    data = _admin_contact_data(team, id=str(contact.pk), email=contact.email, name="Kept Renamed")
    data["contacts-0-team"] = str(team.pk)
    data["contacts-INITIAL_FORMS"] = "1"
    response = admin_client.post(reverse("admin:core_team_change", args=[team.pk]), data)
    assert response.status_code == 302
    assert optin.has_active_optin(tournament.pk, contact.email)
