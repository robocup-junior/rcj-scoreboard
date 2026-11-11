"""Contacts, team identity, private-link revocation and safe team timelines."""

import csv
import importlib
import io
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.csv_import import parse_teams_csv
from core.models import OutboundEmail, StaffGrant, TeamContact
from core.team_contacts import legacy_contacts, linked_teams, parse_contact_lines
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from rescue.documents import DocumentConfig, TeamDocument
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import (
    CabinetFileFactory,
    RescueReservationFactory,
    RescueRunFactory,
    SurveyFactory,
)
from rescue.tests.test_documents import REQUIRED_TEXT_QUESTION
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def portal_url(team, name="team_portal_home", token="account", **kwargs):
    return reverse(
        f"rescue:{name}",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": token,
            **kwargs,
        },
    )


@pytest.fixture
def contact_team(tournament, user):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    team.contacts.create(email=user.email.upper(), kind="mentor", name="Private mentor")
    return team


def test_migration_extracts_unique_legacy_addresses_and_preserves_source(league):
    team = TeamFactory(
        league=league,
        mentor_name="Pat",
        mentor_email="PAT@example.test",
        members="Alex <alex@example.test>; pat@example.test; name without an address",
    )
    migration = importlib.import_module("core.migrations.0032_team_contacts")
    migration.migrate_contacts(apps, SimpleNamespace(connection=connection))
    assert set(team.contacts.values_list("email", "kind", "name")) == {
        ("pat@example.test", "mentor", "Pat"),
        ("alex@example.test", "member", ""),
    }
    team.refresh_from_db()
    assert "name without an address" in team.members
    assert team.mentor_email == "PAT@example.test"


def test_contact_email_is_normalized_and_unique_per_team(contact_team, user):
    assert contact_team.contacts.get().email == user.email.lower()
    with transaction.atomic(), pytest.raises(IntegrityError):
        TeamContact.objects.create(team=contact_team, email=user.email.upper(), kind="member")
    other = TeamFactory(league=contact_team.league)
    other.contacts.create(email=user.email)
    assert set(linked_teams(user)) == {contact_team, other}


@pytest.mark.parametrize("source", ["runtime", "migration"])
@pytest.mark.parametrize(
    "address",
    [
        "member@club.com.рф",
        "member@club.comрф",  # noqa: RUF001 - Cyrillic suffix
        "member@club.com123",
        "member@club.com+tag",
        "member@club.com@other.test",
        "member@club.com-extra",
    ],
)
def test_legacy_contact_extraction_skips_partial_addresses(client, tournament, source, address):
    tournament.is_public = False
    tournament.save()
    members = f"Ivan <{address}>; Alex <alex@example.test>"
    team = TeamFactory(
        league=LeagueFactory(tournament=tournament, league_type="rescue"), members=members
    )
    if source == "runtime":
        for contact in legacy_contacts("", members=members):
            team.contacts.create(**contact)
    else:
        migration = importlib.import_module("core.migrations.0032_team_contacts")
        migration.migrate_contacts(apps, SimpleNamespace(connection=connection))

    assert list(team.contacts.values_list("email", flat=True)) == ["alex@example.test"]
    stranger = UserFactory(email="member@club.com")
    assert team not in linked_teams(stranger)
    client.force_login(stranger)
    assert client.get(portal_url(team)).status_code == 404
    team.refresh_from_db()
    assert team.members == members


@pytest.mark.parametrize("source", ["runtime", "migration"])
def test_legacy_contact_extraction_keeps_sentence_ending_addresses(league, source):
    members = "Contact alex@example.test. Or sam@example.test, thanks."
    team = TeamFactory(league=league, members=members)
    if source == "runtime":
        found = [c["email"] for c in legacy_contacts("", members=members)]
    else:
        migration = importlib.import_module("core.migrations.0032_team_contacts")
        migration.migrate_contacts(apps, SimpleNamespace(connection=connection))
        found = list(team.contacts.order_by("email").values_list("email", flat=True))
    assert sorted(found) == ["alex@example.test", "sam@example.test"]


def test_legacy_contact_extraction_keeps_overlong_addresses_in_source_only(league):
    from django.core.validators import validate_email

    address = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 63, "test"])
    validate_email(address)
    assert len(address) > TeamContact._meta.get_field("email").max_length
    members = f"Long address <{address}>; normal@example.test"
    assert legacy_contacts("", members=members) == [
        {"email": "normal@example.test", "name": "", "kind": "member"}
    ]
    team = TeamFactory(league=league, members=members)
    migration = importlib.import_module("core.migrations.0032_team_contacts")
    migration.migrate_contacts(apps, SimpleNamespace(connection=connection))
    assert list(team.contacts.values_list("email", flat=True)) == ["normal@example.test"]
    team.refresh_from_db()
    assert address in team.members


def test_contact_form_saves_and_deletes_with_team(host_client, contact_team, user):
    team = contact_team
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    original = team.contacts.get()
    data = {
        "name": "New name",
        "country": "SK",
        "contacts-TOTAL_FORMS": "2",
        "contacts-INITIAL_FORMS": "1",
        "contacts-0-id": str(original.pk),
        "contacts-0-kind": "mentor",
        "contacts-0-email": user.email,
        "contacts-0-DELETE": "on",
        "contacts-1-kind": "member",
        "contacts-1-name": "New person",
        "contacts-1-email": "new@example.test",
    }
    assert host_client.post(url, data).status_code == 302
    assert not linked_teams(user).exists()
    assert list(team.contacts.values_list("email", flat=True)) == ["new@example.test"]


def test_invalid_contact_does_not_save_team(host_client, contact_team):
    team = contact_team
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    response = host_client.post(
        url,
        {
            "name": "Must not save",
            "country": "SK",
            "contacts-TOTAL_FORMS": "1",
            "contacts-INITIAL_FORMS": "0",
            "contacts-0-kind": "mentor",
            "contacts-0-email": "invalid",
        },
    )
    assert response.status_code == 400
    team.refresh_from_db()
    assert team.name != "Must not save"


def test_contact_csv_preview_and_confirm_replace_addresses(host_client, league):
    team = TeamFactory(league=league, name="Team")
    team.contacts.create(email="old@example.test")
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(
        [
            "name",
            "country",
            "seed",
            "start_number",
            "mentor_name",
            "mentor_email",
            "members",
            "contacts",
        ]
    )
    writer.writerow(
        [
            "Team",
            "SK",
            "",
            "",
            "",
            "",
            "",
            "mentor | Pat | PAT@example.test\nmember | | alex@example.test",
        ]
    )
    content = text.getvalue().encode()
    parsed = parse_teams_csv(io.BytesIO(content), league)
    assert not parsed.file_errors
    assert parsed.rows[0].data["contacts"][0]["email"] == "pat@example.test"
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    response = host_client.post(
        reverse("tournament:team_import", kwargs=kwargs),
        {"csv_file": SimpleUploadedFile("teams.csv", content)},
    )
    assert response.status_code == 200
    assert (
        host_client.post(reverse("tournament:team_import_confirm", kwargs=kwargs)).status_code
        == 302
    )
    assert set(team.contacts.values_list("email", flat=True)) == {
        "pat@example.test",
        "alex@example.test",
    }


@pytest.mark.parametrize("blank_contacts_column", [False, True])
def test_legacy_csv_preserves_contact_names_and_mentor_kind(
    host_client, contact_team, user, blank_contacts_column
):
    team = contact_team
    text = io.StringIO()
    writer = csv.writer(text)
    header = ["name", "country", "seed", "start_number", "mentor_name", "mentor_email", "members"]
    row = [team.name, "SK", "", "", "", "", f"{user.email}; new@example.test"]
    writer.writerow(header + (["contacts"] if blank_contacts_column else []))
    writer.writerow(row + ([""] if blank_contacts_column else []))
    kwargs = {"slug": team.league.tournament.slug, "abbrev": team.league.abbrev}
    response = host_client.post(
        reverse("tournament:team_import", kwargs=kwargs),
        {"csv_file": SimpleUploadedFile("teams.csv", text.getvalue().encode())},
    )
    assert response.status_code == 200
    assert (
        host_client.post(reverse("tournament:team_import_confirm", kwargs=kwargs)).status_code
        == 302
    )
    current = team.contacts.get(email=user.email)
    assert (current.name, current.kind) == ("Private mentor", "mentor")
    assert team.contacts.get(email="new@example.test").kind == "member"


@pytest.mark.parametrize(
    "text, message",
    [
        ("mentor | A | invalid", "Contact line 1: email: Enter a valid email address."),
        ("admin | A | a@example.test", "Contact line 1: choose mentor or member."),
        (
            "mentor | A | a@example.test\nmember | B | A@example.test",
            "Contact line 2: duplicate email a@example.test.",
        ),
        (
            "mentor | A | a@example.test\nmember | B | ",
            "Contact line 2: email: This field cannot be blank.",
        ),
        ("mentor | a@example.test", "Contact line 1: use kind | name | email."),
    ],
)
def test_contact_csv_rejects_invalid_or_duplicate_addresses(text, message):
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError) as excinfo:
        parse_contact_lines(text)
    assert excinfo.value.messages == [message]


def test_contact_cell_tolerates_loose_separators_and_windows_line_endings():
    assert parse_contact_lines(
        "  Mentor|Pat|  PAT@example.test \r\n\r\nmember |  | b@example.test"
    ) == [
        {"email": "pat@example.test", "name": "Pat", "kind": "mentor"},
        {"email": "b@example.test", "name": "", "kind": "member"},
    ]


def test_mail_sends_once_per_address_and_mentors_only(host_client, tournament, contact_team):
    second = TeamFactory(league=contact_team.league)
    shared = contact_team.contacts.get().email
    second.contacts.create(email=shared, kind="mentor")
    contact_team.contacts.create(email="member@example.test", kind="member")
    url = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    data = {
        "teams": [contact_team.pk, second.pk],
        "subject": "Hello",
        "html_body": "<p>${portal_url}</p>",
    }
    assert host_client.post(url, data).status_code == 200  # two teams: confirm page first
    assert not mail.outbox
    data["confirm_recipients"] = 3
    assert host_client.post(url, data).status_code == 302
    assert {m.to[0] for m in mail.outbox} == {shared, "member@example.test"}
    shared_emails = OutboundEmail.objects.filter(to_email=shared)
    assert shared_emails.count() == 2
    assert all("/rescue/team/" in url for row in shared_emails for url in row.click_map.values())
    data["mentors_only"] = "on"
    data["confirm_recipients"] = 2
    host_client.post(url, data)
    assert len(mail.outbox) == 5
    assert mail.outbox[-1].to == [shared]
    contact_team.contacts.all().delete()
    second.contacts.all().delete()
    # Kept legacy columns never restore a removed address to the mailing list.
    contact_team.mentor_email = shared
    contact_team.save()
    data["confirm_recipients"] = 0
    host_client.post(url, data)
    assert len(mail.outbox) == 5


def test_contact_account_access_and_removal(client, user, contact_team):
    team = contact_team
    profile = get_or_create_team_profile(team)
    private_url = portal_url(team, token=profile.access_token)
    assert client.get(portal_url(team)).status_code == 404
    assert client.get(private_url).status_code == 200
    client.force_login(user)
    response = client.get(portal_url(team))
    assert response.status_code == 200
    assert profile.access_token.encode() not in response.content
    assert b"/my-teams/" in response.content
    team.contacts.all().delete()
    assert client.get(portal_url(team)).status_code == 404
    assert client.get(private_url).status_code == 200


def test_account_access_scoped_to_team_and_tournament(client, user, contact_team):
    client.force_login(user)
    other = TeamFactory(league=contact_team.league)
    assert client.get(portal_url(other)).status_code == 404
    # The portal is open to every team (#402): a soccer team's contact gets in, but only to
    # their own team and tournament.
    soccer = TeamFactory()
    assert client.get(portal_url(soccer)).status_code == 404
    soccer.contacts.create(email=user.email)
    assert client.get(portal_url(soccer)).status_code == 200
    wrong_slug = portal_url(contact_team).replace(
        contact_team.league.tournament.slug, soccer.league.tournament.slug
    )
    assert client.get(wrong_slug).status_code == 404
    user.is_active = False
    user.save()
    assert client.get(portal_url(contact_team)).status_code == 404


def test_contact_has_no_staff_rights_or_deadline_bypass(client, user, contact_team):
    client.force_login(user)
    config = DocumentConfig.objects.create(
        tournament=contact_team.league.tournament,
        league=contact_team.league,
        blocks=[{"block_id": "b1", "title": "General", "questions": [REQUIRED_TEXT_QUESTION]}],
        enabled=True,
    )
    document = TeamDocument.objects.create(
        profile=get_or_create_team_profile(contact_team),
        config=config,
        enabled=True,
        deadline=timezone.now() - timedelta(days=1),
    )
    assert config.pk and document.pk
    response = client.post(portal_url(contact_team, "team_document"), {"q_text": "Must not save"})
    assert response.status_code == 403
    assert not StaffGrant.objects.filter(user=user).exists()
    staff_url = reverse(
        "rescue:cabinet_browse", kwargs={"slug": contact_team.league.tournament.slug}
    )
    assert client.get(staff_url).status_code == 403


def test_account_services_keep_account_links_and_recheck_contacts(
    client, user, contact_team, tmp_path, settings
):
    settings.MEDIA_ROOT = tmp_path
    team = contact_team
    profile = get_or_create_team_profile(team)
    config = DocumentConfig.objects.create(
        tournament=team.league.tournament,
        league=team.league,
        blocks=[{"block_id": "b1", "title": "General", "questions": [REQUIRED_TEXT_QUESTION]}],
        enabled=True,
    )
    TeamDocument.objects.create(
        profile=profile, config=config, enabled=True, deadline=timezone.now() + timedelta(days=1)
    )
    file = CabinetFileFactory(tournament=team.league.tournament, team=team)
    survey = SurveyFactory(tournament=team.league.tournament)
    reservation = RescueReservationFactory(tournament=team.league.tournament, leagues=[team.league])
    client.force_login(user)
    urls = [
        portal_url(team),
        portal_url(team, "team_document"),
        portal_url(team, "team_cabinet"),
        portal_url(team, "team_cabinet_file", file_pk=file.pk),
        portal_url(team, "team_survey", survey_pk=survey.pk),
        portal_url(team, "team_reservation", reservation_pk=reservation.pk),
    ]
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200, (url, response.status_code)
        if response.streaming:
            # The test client wraps iteration to close files without closing
            # the PostgreSQL connection inside this test's transaction.
            b"".join(response.streaming_content)
        else:
            assert profile.access_token.encode() not in response.content
    response = client.post(portal_url(team, "team_document"), {"q_text": "hello"})
    assert response.status_code == 302
    assert "/account/" in response.url
    assert config.pk
    team.contacts.all().delete()
    for url in urls:
        assert client.get(url).status_code == 404
    assert client.post(portal_url(team, "team_document_upload_image"), {}).status_code == 404


def test_host_rotation_revokes_all_previous_private_service_links(
    host_client, contact_team, user, client
):
    team = contact_team
    profile = get_or_create_team_profile(team)
    old = profile.access_token
    url = reverse(
        "rescue:team_portal_regenerate",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )
    assert host_client.get(url).status_code == 200
    profile.refresh_from_db()
    assert profile.access_token == old  # confirmation GET is read only
    assert host_client.post(url).status_code == 302
    profile.refresh_from_db()
    assert profile.access_token != old
    assert client.get(portal_url(team, token=old)).status_code == 404
    assert client.get(portal_url(team, token=profile.access_token)).status_code == 200
    client.force_login(user)
    assert client.get(portal_url(team)).status_code == 200
    assert client.post(url).status_code == 403


def test_staff_portal_buttons_and_scope(client_for, contact_team):
    team = contact_team
    get_or_create_team_profile(team)
    slug = team.league.tournament.slug
    url = reverse("rescue:cabinet_team", kwargs={"slug": slug, "team_pk": team.pk})
    body = client_for("host").get(url).content
    assert (
        b"Open team portal" in body and b"Copy portal link" in body and b"Regenerate link" in body
    )
    committee_user = UserFactory()
    StaffGrant.objects.create(
        user=committee_user, tournament=team.league.tournament, role="rescue.committee"
    )
    from django.test import Client

    committee = Client()
    committee.force_login(committee_user)
    response = committee.get(portal_url(team))
    assert response.status_code == 200
    rotate = reverse("rescue:team_portal_regenerate", kwargs={"slug": slug, "team_pk": team.pk})
    assert committee.post(rotate).status_code == 403


def test_my_teams_lists_only_current_contacts_and_own_recent_results(client, user, contact_team):
    other = TeamFactory(league=contact_team.league, name="Other private team")
    second = TeamFactory(league=contact_team.league)
    second.contacts.create(email=user.email)
    client.force_login(user)
    response = client.get(reverse("core:my_teams"))
    assert response.status_code == 200
    assert (
        contact_team.name.encode() in response.content and second.name.encode() in response.content
    )
    assert other.name.encode() not in response.content
    assert b"Private mentor" not in response.content
    contact_team.contacts.all().delete()
    assert contact_team.name.encode() not in client.get(reverse("core:my_teams")).content


def test_public_schedule_is_visibility_safe_and_in_tournament_timezone(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, league_type="rescue")
    public_tournament.timezone = "Europe/Bratislava"
    public_tournament.save()
    team = TeamFactory(league=league, mentor_email="secret@example.test", members="Private member")
    run = RescueRunFactory(
        team=team,
        stage=StageFactory(league=league, league_app="rescue", stage_type="line", status="open"),
        start_time=timezone.datetime(2026, 7, 1, 10, tzinfo=timezone.get_default_timezone()),
        score=1234567,
        comment="private comment",
    )
    run.map.name = "SECRET MAP"
    run.map.save()
    token = get_or_create_team_profile(team).access_token
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev, "team_pk": team.pk},
    )
    response = client.get(url)
    assert response.status_code == 200
    for private in [
        token,
        "secret@example.test",
        "Private member",
        "SECRET MAP",
        "1234567",
        "private comment",
    ]:
        assert private.encode() not in response.content
    assert b"12:00" in response.content and run.field.name.encode() in response.content
    public_tournament.is_public = False
    public_tournament.save()
    assert client.get(url).status_code == 404


def test_soccer_schedule_orders_upcoming_and_shows_own_results(client, user, public_tournament):
    league = LeagueFactory(tournament=public_tournament)
    team = TeamFactory(league=league)
    team.contacts.create(email=user.email)
    stage = StageFactory(league=league)
    later = MatchFactory(
        stage=stage, home_team=team, scheduled_start=timezone.now() + timedelta(hours=2)
    )
    sooner = MatchFactory(
        stage=stage, home_team=team, scheduled_start=timezone.now() + timedelta(hours=1)
    )
    MatchFactory(
        stage=stage,
        home_team=team,
        status="completed",
        home_goals=12,
        away_goals=3,
        reported_by=user,
        reported_at=timezone.now(),
    )
    client.force_login(user)
    response = client.get(reverse("core:my_teams"))
    assert response.content.index(sooner.away_team.name.encode()) < response.content.index(
        later.away_team.name.encode()
    )
    assert b"12 : 3" in response.content


def test_public_schedule_hides_draft_events_and_contact_fields(client, public_tournament):
    team = TeamFactory(league=LeagueFactory(tournament=public_tournament, league_type="rescue"))
    team.contacts.create(email="private-contact@example.test", name="Private Contact Name")
    draft = StageFactory(league=team.league, league_app="rescue", stage_type="line", status="draft")
    RescueRunFactory(team=team, stage=draft)
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": public_tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )
    response = client.get(url)
    assert b"No runs or matches scheduled yet" in response.content
    assert draft.name.encode() not in response.content
    for name, kwargs in [("team_list", {"abbrev": team.league.abbrev}), ("team_list_all", {})]:
        body = client.get(
            reverse(f"tournament:{name}", kwargs={"slug": public_tournament.slug, **kwargs})
        ).content
        assert b"private-contact@example.test" not in body
        assert b"Private Contact Name" not in body


def test_landing_team_picker_scopes_team_and_rejects_invalid_ids(client, public_tournament):
    team = TeamFactory(league=LeagueFactory(tournament=public_tournament))
    other = TeamFactory()
    url = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    assert team.name.encode() in client.get(url).content
    assert client.get(url, {"team": team.pk}).status_code == 302
    assert client.get(url, {"team": other.pk}).status_code == 404
    assert client.get(url, {"team": "invalid"}).status_code == 404


def test_contact_form_rejects_duplicate_emails_and_rolls_back(host_client, contact_team):
    team = contact_team
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    response = host_client.post(
        url,
        {
            "name": "Must not save",
            "country": "SK",
            "contacts-TOTAL_FORMS": "2",
            "contacts-INITIAL_FORMS": "0",
            "contacts-0-kind": "mentor",
            "contacts-0-email": "same@example.test",
            "contacts-1-kind": "member",
            "contacts-1-email": "SAME@example.test",
        },
    )
    assert response.status_code == 400
    team.refresh_from_db()
    assert team.name != "Must not save"
    assert team.contacts.count() == 1


@pytest.mark.parametrize("delete_original", [False, True])
def test_contact_form_race_rolls_back_team_update(
    host_client, contact_team, monkeypatch, delete_original
):
    team = contact_team
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )

    def fail_save(*args, **kwargs):
        raise IntegrityError("contact race")

    monkeypatch.setattr(TeamContact, "save", fail_save)
    data = {
        "name": "Must not save",
        "country": "SK",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-0-kind": "mentor",
        "contacts-0-email": "new@example.test",
    }
    if delete_original:
        data.update(
            {
                "contacts-TOTAL_FORMS": "2",
                "contacts-INITIAL_FORMS": "1",
                "contacts-0-id": str(team.contacts.get().pk),
                "contacts-0-email": team.contacts.get().email,
                "contacts-0-DELETE": "on",
                "contacts-1-kind": "mentor",
                "contacts-1-email": "new@example.test",
            }
        )
    response = host_client.post(url, data)
    assert response.status_code == 400
    assert b"A team or contact with these details already exists." in response.content
    assert b"contact race" not in response.content
    team.refresh_from_db()
    assert team.name != "Must not save"
    assert team.contacts.count() == 1


def test_account_upload_and_survey_reservation_redirects_never_reveal_token(
    client, user, contact_team, settings, tmp_path
):
    from rescue.tests.factories import RescueReservationSlotFactory
    from rescue.tests.test_documents import _png_upload

    settings.MEDIA_ROOT = tmp_path
    team = contact_team
    profile = get_or_create_team_profile(team)
    config = DocumentConfig.objects.create(
        tournament=team.league.tournament,
        league=team.league,
        enabled=True,
        blocks=[{"block_id": "b", "title": "Robot", "questions": [REQUIRED_TEXT_QUESTION]}],
    )
    TeamDocument.objects.create(
        profile=profile, config=config, enabled=True, deadline=timezone.now() + timedelta(days=1)
    )
    survey = SurveyFactory(tournament=team.league.tournament)
    reservation = RescueReservationFactory(tournament=team.league.tournament, leagues=[team.league])
    slot = RescueReservationSlotFactory(reservation=reservation)
    client.force_login(user)
    upload = client.post(
        portal_url(team, "team_document_upload_image"),
        {"question_id": "q_text", "file": _png_upload()},
    )
    assert upload.status_code == 200
    assert profile.access_token.encode() not in upload.content
    response = client.post(portal_url(team, "team_survey", survey_pk=survey.pk), {})
    assert response.status_code == 302
    assert "/account/" in response.url
    response = client.post(
        portal_url(team, "team_reservation", reservation_pk=reservation.pk), {"slot_pk": slot.pk}
    )
    assert response.status_code == 302
    assert "/account/" in response.url
    assert profile.access_token not in response.url


def test_rotation_keeps_documents_and_revokes_every_service(host_client, contact_team):
    team = contact_team
    profile = get_or_create_team_profile(team)
    config = DocumentConfig.objects.create(tournament=team.league.tournament, league=team.league)
    document = TeamDocument.objects.create(
        profile=profile, config=config, answers={"q_text": "keep me"}
    )
    old_token = profile.access_token
    rotate = reverse(
        "rescue:team_portal_regenerate",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )
    host_client.post(rotate)
    document.refresh_from_db()
    assert document.answers == {"q_text": "keep me"}
    for name, kwargs in [
        ("team_document", {}),
        ("team_cabinet", {}),
        ("team_document_upload_image", {}),
        ("team_cabinet_file", {"file_pk": 1}),
        ("team_survey", {"survey_pk": 1}),
        ("team_reservation", {"reservation_pk": 1}),
    ]:
        url = portal_url(team, name, token=old_token, **kwargs)
        assert host_client.get(url).status_code == 404
        assert host_client.post(url, {}).status_code == 404


def test_schedule_ignores_cross_league_bad_data_and_cancelled_public_events(public_tournament):
    from core.team_schedule import team_schedule
    from soccer.models import Match

    team = TeamFactory(league=LeagueFactory(tournament=public_tournament))
    own_stage = StageFactory(league=team.league, status="open")
    cancelled = MatchFactory(
        stage=own_stage,
        home_team=team,
        status="cancelled",
        scheduled_start=timezone.now() + timedelta(days=1),
    )
    foreign = MatchFactory(stage=StageFactory(status="open"))
    with unlogged_writes("test data: a raw import's cross-league match"):
        Match.objects.filter(pk=foreign.pk).update(home_team=team)
    # Raw imports can bypass model validation. Never display the foreign stage.
    schedule = team_schedule(team, public=True)
    assert not schedule["upcoming"] and not schedule["unscheduled"] and not schedule["past"]
    private_schedule = team_schedule(team, include_results=True)
    assert len(private_schedule["past"]) == 1
    assert private_schedule["past"][0].round == f"Match {cancelled.sequence}"


def test_private_recent_score_has_linked_team_first(user, league):
    from core.team_schedule import team_schedule

    team = TeamFactory(league=league)
    MatchFactory(
        stage=StageFactory(league=league),
        away_team=team,
        status="completed",
        home_goals=12,
        away_goals=3,
        reported_by=user,
        reported_at=timezone.now(),
    )
    assert team_schedule(team, include_results=True)["past"][0].result == "3 : 12"


def test_contact_form_existing_duplicate_has_readable_error(host_client, contact_team, user):
    team = contact_team
    original = team.contacts.get()
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    response = host_client.post(
        url,
        {
            "name": "Must not save",
            "country": "SK",
            "contacts-TOTAL_FORMS": "2",
            "contacts-INITIAL_FORMS": "1",
            "contacts-0-id": str(original.pk),
            "contacts-0-kind": "mentor",
            "contacts-0-email": user.email,
            "contacts-1-kind": "member",
            "contacts-1-email": user.email.upper(),
        },
    )
    assert response.status_code == 400
    assert b"Each contact email may appear only once per team." in response.content
    assert b"core_teamcontact_email_ci_uniq" not in response.content
    team.refresh_from_db()
    assert team.name != "Must not save"
    assert team.contacts.count() == 1


@pytest.mark.parametrize("replace_existing", [False, True])
def test_contact_form_can_replace_deleted_address(
    host_client, contact_team, user, replace_existing
):
    team = contact_team
    original = team.contacts.get()
    replacement = team.contacts.create(email="replacement@example.test", kind="member")
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    data = {
        "name": team.name,
        "country": "SK",
        "contacts-TOTAL_FORMS": "2",
        "contacts-INITIAL_FORMS": "1",
        "contacts-0-id": str(original.pk),
        "contacts-0-kind": "mentor",
        "contacts-0-email": user.email,
        "contacts-0-DELETE": "on",
        "contacts-1-kind": "member",
        "contacts-1-name": "Replacement contact",
        "contacts-1-email": user.email.upper(),
    }
    if replace_existing:
        # Save the edited replacement before the deleted row in form order.
        data.update(
            {
                "contacts-INITIAL_FORMS": "2",
                "contacts-0-id": str(replacement.pk),
                "contacts-0-kind": "member",
                "contacts-0-name": "Replacement contact",
                "contacts-0-email": user.email.upper(),
                "contacts-0-DELETE": "",
                "contacts-1-id": str(original.pk),
                "contacts-1-kind": "mentor",
                "contacts-1-email": user.email,
                "contacts-1-DELETE": "on",
            }
        )
    else:
        replacement.delete()
    assert host_client.post(url, data).status_code == 302
    assert not team.contacts.filter(pk=original.pk).exists()
    assert list(team.contacts.values_list("email", "name", "kind")) == [
        (user.email.lower(), "Replacement contact", "member")
    ]


def test_contact_formset_commit_false_defers_replacement(contact_team, user):
    from core.forms.team import TeamContactFormSet

    original = contact_team.contacts.get()
    formset = TeamContactFormSet(
        instance=contact_team,
        prefix="contacts",
        data={
            "contacts-TOTAL_FORMS": "2",
            "contacts-INITIAL_FORMS": "1",
            "contacts-0-id": str(original.pk),
            "contacts-0-kind": "mentor",
            "contacts-0-email": user.email,
            "contacts-0-DELETE": "on",
            "contacts-1-kind": "member",
            "contacts-1-email": user.email.upper(),
        },
    )
    assert formset.is_valid()
    instances = formset.save(commit=False)
    assert len(instances) == 1
    assert instances[0].pk is None
    assert formset.deleted_objects == [original]
    assert contact_team.contacts.get().pk == original.pk


def _archive(tournament):
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()


def test_archived_account_portal_opens_an_existing_profile_and_mints_none(
    client, user, contact_team
):
    from rescue.models import RescueTeamProfile

    other = TeamFactory(league=contact_team.league)
    other.contacts.create(email=user.email, kind="member")
    profile = get_or_create_team_profile(contact_team)
    _archive(contact_team.league.tournament)
    client.force_login(user)

    assert client.get(portal_url(contact_team)).status_code == 200
    assert client.get(portal_url(other)).status_code == 404
    assert list(RescueTeamProfile.objects.values_list("pk", flat=True)) == [profile.pk]


def test_archived_team_lists_link_only_existing_portals(client_for, contact_team):
    from rescue.models import RescueTeamProfile

    league = contact_team.league
    get_or_create_team_profile(contact_team)
    unlinked = TeamFactory(league=league, name="No portal yet")
    _archive(league.tournament)
    host = client_for("host")

    for name, kwargs in [("team_list", {"abbrev": league.abbrev}), ("team_list_all", {})]:
        url = reverse(f"tournament:{name}", kwargs={"slug": league.tournament.slug, **kwargs})
        response = host.get(url)
        assert response.status_code == 200
        assert response.content.count(b"Open team portal") == 1
    edit = reverse(
        "tournament:team_edit",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": unlinked.pk},
    )
    assert host.get(edit).status_code == 200
    assert not RescueTeamProfile.objects.filter(team=unlinked).exists()


def _portal_pages(league):
    slug = league.tournament.slug
    return [
        reverse("tournament:team_list", kwargs={"slug": slug, "abbrev": league.abbrev}),
        reverse("tournament:team_list_all", kwargs={"slug": slug}),
        reverse("rescue:cabinet_league", kwargs={"slug": slug, "abbrev": league.abbrev}),
    ]


@pytest.mark.parametrize("archived", [False, True])
def test_team_pages_create_no_portal_profiles_on_get(client_for, contact_team, archived):
    from rescue.models import RescueTeamProfile

    league = contact_team.league
    TeamFactory(league=league)
    if archived:
        _archive(league.tournament)
    host = client_for("host")
    for url in _portal_pages(league):
        assert host.get(url).status_code == 200, url
    edit = reverse(
        "tournament:team_edit",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": contact_team.pk},
    )
    assert host.get(edit).status_code == 200
    assert RescueTeamProfile.objects.count() == 0


def test_live_team_list_offers_create_link_to_hosts_only(client_for, contact_team):
    league = contact_team.league
    url = _portal_pages(league)[0]
    body = client_for("host").get(url).content
    assert b"Create portal link" in body and b"Copy portal link" not in body
    get_or_create_team_profile(contact_team)
    body = client_for("host").get(url).content
    assert b"Copy portal link" in body and b"Create portal link" not in body


def test_portal_create_action_is_staff_only_logged_and_idempotent(
    client_for, contact_team, client, user
):
    from auditlog.models import LogEntry

    from rescue.models import RescueTeamProfile

    team = contact_team
    url = reverse(
        "rescue:team_portal_create",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )
    assert client_for("host").get(url).status_code == 405
    client.force_login(user)
    assert client.post(url).status_code == 403
    assert RescueTeamProfile.objects.count() == 0
    assert client_for("anon").post(url).status_code in (302, 401, 403, 404)
    for kind in ("referee", "soccer.committee"):
        assert client_for(kind).post(url).status_code == 403
    assert RescueTeamProfile.objects.count() == 0

    host = client_for("host")
    assert host.post(url).status_code == 302
    profile = RescueTeamProfile.objects.get(team=team)
    entry = LogEntry.objects.get_for_object(profile).get()
    assert entry.action == LogEntry.Action.CREATE
    assert entry.additional_data["tournament_id"] == team.league.tournament_id
    assert profile.access_token not in str(entry.changes)
    token = profile.access_token
    assert host.post(url).status_code == 302
    profile.refresh_from_db()
    assert profile.access_token == token
    assert LogEntry.objects.get_for_object(profile).count() == 1


def test_rescue_committee_creates_portal_link_and_sees_button(client_for, contact_team):
    from auditlog.models import LogEntry

    from rescue.models import RescueTeamProfile

    team = contact_team
    slug = team.league.tournament.slug
    url = reverse("rescue:team_portal_create", kwargs={"slug": slug, "team_pk": team.pk})
    committee = client_for("rescue.committee")
    page = reverse("rescue:cabinet_team", kwargs={"slug": slug, "team_pk": team.pk})
    assert b"Create portal link" in committee.get(page).content
    assert RescueTeamProfile.objects.count() == 0
    assert committee.post(url).status_code == 302
    profile = RescueTeamProfile.objects.get(team=team)
    assert LogEntry.objects.get_for_object(profile).get().action == LogEntry.Action.CREATE
    assert b"Create portal link" not in committee.get(page).content


def test_soccer_committee_gets_no_portal_create_button(client_for, contact_team):
    team = contact_team
    slug = team.league.tournament.slug
    page = reverse("rescue:cabinet_team", kwargs={"slug": slug, "team_pk": team.pk})
    assert client_for("soccer.committee").get(page).status_code == 403


def test_portal_create_action_is_locked_when_archived(client_for, contact_team):
    from rescue.models import RescueTeamProfile

    _archive(contact_team.league.tournament)
    url = reverse(
        "rescue:team_portal_create",
        kwargs={"slug": contact_team.league.tournament.slug, "team_pk": contact_team.pk},
    )
    assert client_for("host").post(url).status_code == 423
    assert RescueTeamProfile.objects.count() == 0


def test_first_account_visit_to_the_portal_home_writes_nothing(client, user, contact_team):
    from rescue.models import RescueTeamProfile

    client.force_login(user)
    assert client.get(portal_url(contact_team)).status_code == 200
    assert RescueTeamProfile.objects.count() == 0


def test_team_list_query_count_does_not_grow_per_row(
    client_for, contact_team, django_assert_max_num_queries
):
    league = contact_team.league
    url = _portal_pages(league)[0]
    host = client_for("host")
    host.get(url)  # warm caches
    with CaptureQueriesContext(connection) as few:
        host.get(url)
    for _ in range(5):
        TeamFactory(league=league)
    with CaptureQueriesContext(connection) as many:
        host.get(url)
    portal = lambda ctx: [q for q in ctx.captured_queries if "rescueteamprofile" in q["sql"]]  # noqa: E731
    assert len(portal(many)) == len(portal(few)) == 1
    assert len(many) <= len(few) + 5  # unrelated per-row work is not this fix's concern
