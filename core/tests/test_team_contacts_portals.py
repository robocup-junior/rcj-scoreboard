"""Contacts, team identity, private-link revocation and safe team timelines."""

import csv
import io
from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import OutboundEmail, TeamContact
from core.teams.contacts import legacy_contacts, linked_teams, parse_contact_lines
from core.teams.csv_import import parse_teams_csv
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from core.tests.team_contact_messaging_helpers import _edit_url
from core.tests.team_import_views_helpers import _confirm_preview
from rescue.tests.factories import (
    RescueRunFactory,
)
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import get_home, pick_rows, team_edit_token

pytestmark = pytest.mark.django_db


def _contact_team(tournament, user):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    team.contacts.create(email=user.email.upper(), kind="mentor", name="Private mentor")
    return team


@pytest.fixture
def contact_team(tournament, user):
    return _contact_team(tournament, user)


def _team_post(team, **extra):
    return {"name": "Must not save", "country": "SK", "token": team_edit_token(team), **extra}


def test_contact_addresses_are_normalised_unique_and_parsed_from_text(contact_team, user):
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    assert contact_team.contacts.get().email == user.email.lower()
    with transaction.atomic(), pytest.raises(IntegrityError):
        TeamContact.objects.create(team=contact_team, email=user.email.upper(), kind="member")
    other = TeamFactory(league=contact_team.league)
    other.contacts.create(email=user.email)
    assert set(linked_teams(user)) == {contact_team, other}

    # Legacy contact extraction skips partial addresses (a stranger is not linked by them) ...
    stranger = UserFactory(email="member@club.com")
    for address in (
        "member@club.comрф",  # noqa: RUF001 - Cyrillic suffix
        "member@club.com123",
        "member@club.com@other.test",
    ):
        members = f"Ivan <{address}>; Alex <alex@example.test>"
        team = TeamFactory(league=contact_team.league, members=members)
        for contact in legacy_contacts("", members=members):
            team.contacts.create(**contact)
        assert list(team.contacts.values_list("email", flat=True)) == ["alex@example.test"], address
        assert team not in linked_teams(stranger)
        team.refresh_from_db()
        assert team.members == members
    # ... keeps sentence-ending addresses, and leaves overlong ones in the source only.
    members = "Contact alex@example.test. Or sam@example.test, thanks."
    found = [c["email"] for c in legacy_contacts("", members=members)]
    assert sorted(found) == ["alex@example.test", "sam@example.test"]
    # ... and the ones next to a separator, a quote or an exclamation mark, but no part of one.
    for members, expected in (
        ("alex@example.test/sam@example.test", ["alex@example.test", "sam@example.test"]),
        ("|alex@example.test|sam@example.test|", ["alex@example.test", "sam@example.test"]),
        ("Write to alex@example.test!", ["alex@example.test"]),
        (
            "'alex@example.test' or *o'brien@example.test*?",
            ["alex@example.test", "o'brien@example.test"],
        ),
        ("member@club.com.рф/alex@example.test!", ["alex@example.test"]),
        ("member@club.com@other.test!", []),
    ):
        assert [c["email"] for c in legacy_contacts("", members=members)] == expected, members
    address = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 63, "test"])
    validate_email(address)
    assert len(address) > TeamContact._meta.get_field("email").max_length
    assert legacy_contacts("", members=f"Long address <{address}>; normal@example.test") == [
        {"email": "normal@example.test", "name": "", "kind": "member"}
    ]

    # The contact cell: loose separators and Windows line endings are fine, bad lines are named.
    assert parse_contact_lines(
        "  Mentor|Pat|  PAT@example.test \r\n\r\nmember |  | b@example.test"
    ) == [
        {"email": "pat@example.test", "name": "Pat", "kind": "mentor"},
        {"email": "b@example.test", "name": "", "kind": "member"},
    ]
    for text, message in [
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
    ]:
        with pytest.raises(ValidationError) as excinfo:
            parse_contact_lines(text)
        assert excinfo.value.messages == [message]


def test_the_contact_form_saves_and_deletes_with_the_team_and_rolls_back_on_errors(
    host_client, tournament, contact_team, user, monkeypatch
):
    team = contact_team
    url = _edit_url(team)
    # The role list offers member and mentor with the current kind ticked; so does the empty row.
    html = host_client.get(url).content.decode()
    assert pick_rows(html, "contacts-0-kind") == [
        ("member", "Member", False),
        ("mentor", "Mentor", True),
    ]
    assert [row[:2] for row in pick_rows(html, "contacts-1-kind")] == [
        ("member", "Member"),
        ("mentor", "Mentor"),
    ]

    # An invalid contact does not save the team; a duplicate address (also an existing one) neither.
    base = {"contacts-TOTAL_FORMS": "1", "contacts-INITIAL_FORMS": "0", "contacts-0-kind": "mentor"}
    response = host_client.post(url, _team_post(team, **base, **{"contacts-0-email": "invalid"}))
    assert response.status_code == 400
    response = host_client.post(
        url,
        _team_post(
            team,
            **{
                "contacts-TOTAL_FORMS": "2",
                "contacts-INITIAL_FORMS": "0",
                "contacts-0-kind": "mentor",
                "contacts-0-email": "same@example.test",
                "contacts-1-kind": "member",
                "contacts-1-email": "SAME@example.test",
            },
        ),
    )
    assert response.status_code == 400
    original = team.contacts.get()
    response = host_client.post(
        url,
        _team_post(
            team,
            **{
                "contacts-TOTAL_FORMS": "2",
                "contacts-INITIAL_FORMS": "1",
                "contacts-0-id": str(original.pk),
                "contacts-0-kind": "mentor",
                "contacts-0-email": user.email,
                "contacts-1-kind": "member",
                "contacts-1-email": user.email.upper(),
            },
        ),
    )
    assert response.status_code == 400
    assert b"Each contact email may appear only once per team." in response.content
    assert b"core_teamcontact_email_ci_uniq" not in response.content
    team.refresh_from_db()
    assert team.name != "Must not save" and team.contacts.count() == 1

    # A race on saving a contact rolls the team update back, with and without a deleted original.
    with monkeypatch.context() as patched:

        def fail_save(*args, **kwargs):
            raise IntegrityError("contact race")

        patched.setattr(TeamContact, "save", fail_save)
        for delete_original in (False, True):
            data = {**base, "contacts-0-email": "new@example.test"}
            if delete_original:
                data.update(
                    {
                        "contacts-TOTAL_FORMS": "2",
                        "contacts-INITIAL_FORMS": "1",
                        "contacts-0-id": str(original.pk),
                        "contacts-0-email": original.email,
                        "contacts-0-DELETE": "on",
                        "contacts-1-kind": "mentor",
                        "contacts-1-email": "new@example.test",
                    }
                )
            response = host_client.post(url, _team_post(team, **data))
            assert response.status_code == 400
            assert b"A team or contact with these details already exists." in response.content
            assert b"contact race" not in response.content
            team.refresh_from_db()
            assert team.name != "Must not save" and team.contacts.count() == 1

    # A deleted address can be taken again by a new row, in either order of the rows.
    for replace_existing in (False, True):
        other = _contact_team(tournament, UserFactory(email=f"replace{replace_existing}@x.test"))
        old = other.contacts.get()
        email = old.email
        replacement = other.contacts.create(email="replacement@example.test", kind="member")
        data = {
            "name": other.name,
            "country": "SK",
            "contacts-TOTAL_FORMS": "2",
            "contacts-INITIAL_FORMS": "1",
            "contacts-0-id": str(old.pk),
            "contacts-0-kind": "mentor",
            "contacts-0-email": email,
            "contacts-0-DELETE": "on",
            "contacts-1-kind": "member",
            "contacts-1-name": "Replacement contact",
            "contacts-1-email": email.upper(),
        }
        if replace_existing:
            # Save the edited replacement before the deleted row in form order.
            data.update(
                {
                    "contacts-INITIAL_FORMS": "2",
                    "contacts-0-id": str(replacement.pk),
                    "contacts-0-kind": "member",
                    "contacts-0-name": "Replacement contact",
                    "contacts-0-email": email.upper(),
                    "contacts-0-DELETE": "",
                    "contacts-1-id": str(old.pk),
                    "contacts-1-kind": "mentor",
                    "contacts-1-email": email,
                    "contacts-1-DELETE": "on",
                }
            )
        else:
            replacement.delete()
        data["token"] = team_edit_token(other)
        assert host_client.post(_edit_url(other), data).status_code == 302
        assert not other.contacts.filter(pk=old.pk).exists()
        assert list(other.contacts.values_list("email", "name", "kind")) == [
            (email.lower(), "Replacement contact", "member")
        ]

    # Saving deletes the old contact and adds the new one; the old address no longer links.
    data = {
        "name": "New name",
        "country": "SK",
        "token": team_edit_token(team),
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

    # Committing the formset without saving defers the replacement.
    from core.forms.team import TeamContactFormSet

    spare = _contact_team(tournament, UserFactory())
    first = spare.contacts.get()
    formset = TeamContactFormSet(
        instance=spare,
        prefix="contacts",
        data={
            "contacts-TOTAL_FORMS": "2",
            "contacts-INITIAL_FORMS": "1",
            "contacts-0-id": str(first.pk),
            "contacts-0-kind": "mentor",
            "contacts-0-email": first.email,
            "contacts-0-DELETE": "on",
            "contacts-1-kind": "member",
            "contacts-1-email": first.email.upper(),
        },
    )
    assert formset.is_valid()
    instances = formset.save(commit=False)
    assert len(instances) == 1
    assert instances[0].pk is None
    assert formset.deleted_objects == [first]
    assert spare.contacts.get().pk == first.pk


@pytest.mark.sweep
def test_the_teams_csv_replaces_contact_addresses_and_keeps_legacy_names(
    host_client, league, contact_team, user
):
    def upload(target, header, row):
        text = io.StringIO()
        writer = csv.writer(text)
        writer.writerow(header)
        writer.writerow(row)
        content = text.getvalue().encode()
        kwargs = {"slug": target.tournament.slug, "abbrev": target.abbrev}
        response = host_client.post(
            reverse("tournament:team_import", kwargs=kwargs),
            {"csv_file": SimpleUploadedFile("teams.csv", content)},
        )
        assert response.status_code == 200
        confirm = _confirm_preview(host_client, target)
        assert confirm.status_code == 302
        return content

    team = TeamFactory(league=league, name="Team")
    team.contacts.create(email="old@example.test")
    header = ["name", "country", "seed", "start_number", "mentor_name", "mentor_email", "members"]
    contacts_cell = "mentor | Pat | PAT@example.test\nmember | | alex@example.test"
    content = upload(
        league, [*header, "contacts"], ["Team", "SK", "", "", "", "", "", contacts_cell]
    )
    parsed = parse_teams_csv(io.BytesIO(content), league)
    assert parsed.rows[0].data["contacts"][0]["email"] == "pat@example.test"
    assert set(team.contacts.values_list("email", flat=True)) == {
        "pat@example.test",
        "alex@example.test",
    }

    # A legacy file (members column only, or a blank contacts column) keeps names and the mentor kind.
    for blank_contacts_column in (False, True):
        row = [contact_team.name, "SK", "", "", "", "", f"{user.email}; new@example.test"]
        upload(
            contact_team.league,
            header + (["contacts"] if blank_contacts_column else []),
            row + ([""] if blank_contacts_column else []),
        )
        current = contact_team.contacts.get(email=user.email)
        assert (current.name, current.kind) == ("Private mentor", "mentor")
        assert contact_team.contacts.get(email="new@example.test").kind == "member"


def test_mail_sends_once_per_address_and_to_mentors_only(host_client, tournament, contact_team):
    second = TeamFactory(league=contact_team.league)
    shared = contact_team.contacts.get().email
    second.contacts.create(email=shared, kind="mentor")
    contact_team.contacts.create(email="member@example.test", kind="member")
    url = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    data = {
        "audience": [f"t:{contact_team.pk}", f"t:{second.pk}"],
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
    assert all(
        f"/team/{row.team_id}/" in url for row in shared_emails for url in row.click_map.values()
    )
    data["audience__contacts"] = [f"c:{contact_team.league.league_type}:mentor"]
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


@pytest.mark.sweep
def test_a_contacts_home_and_coming_up_list_only_their_current_teams(
    client, user, contact_team, public_tournament
):
    other = TeamFactory(league=contact_team.league, name="Other private team")
    second = TeamFactory(league=contact_team.league)
    second.contacts.create(email=user.email)
    client.force_login(user)
    response = get_home(client)
    assert response.status_code == 200
    assert (
        contact_team.name.encode() in response.content and second.name.encode() in response.content
    )
    assert other.name.encode() not in response.content
    assert b"Private mentor" not in response.content
    contact_team.contacts.all().delete()
    assert contact_team.name.encode() not in get_home(client).content
    assert client.get("/my-teams/").status_code == 404

    # The team's portal orders its upcoming matches.
    playing = TeamFactory(league=LeagueFactory(tournament=public_tournament))
    playing.contacts.create(email=user.email)
    stage = StageFactory(league=playing.league)
    later = MatchFactory(
        stage=stage, home_team=playing, scheduled_start=timezone.now() + timedelta(hours=2)
    )
    sooner = MatchFactory(
        stage=stage, home_team=playing, scheduled_start=timezone.now() + timedelta(hours=1)
    )
    response = client.get(
        reverse("portal:home", kwargs={"slug": public_tournament.slug, "team_pk": playing.pk})
    )
    assert response.content.index(sooner.away_team.name.encode()) < response.content.index(
        later.away_team.name.encode()
    )


@pytest.mark.sweep
def test_the_public_team_schedule_is_visibility_safe_and_scoped(client, public_tournament):
    from core.teams.schedule import team_schedule
    from soccer.models import Match

    # The landing page's team picker scopes the team and rejects invalid ids.
    team = TeamFactory(league=LeagueFactory(tournament=public_tournament))
    other = TeamFactory()
    url = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    assert team.name.encode() in client.get(url).content
    assert client.get(url, {"team": team.pk}).status_code == 302
    assert client.get(url, {"team": other.pk}).status_code == 404
    assert client.get(url, {"team": "invalid"}).status_code == 404

    # Draft stages and contact fields are not public.
    league = LeagueFactory(tournament=public_tournament, league_type="rescue")
    drafted = TeamFactory(league=league)
    drafted.contacts.create(email="private-contact@example.test", name="Private Contact Name")
    draft = StageFactory(league=league, league_app="rescue", stage_type="line", status="draft")
    RescueRunFactory(team=drafted, stage=draft)
    schedule_url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev, "team_pk": drafted.pk},
    )
    response = client.get(schedule_url)
    assert b"No runs or matches scheduled yet" in response.content
    assert draft.name.encode() not in response.content
    for name, kwargs in [("team_list", {"abbrev": league.abbrev}), ("team_list_all", {})]:
        body = client.get(
            reverse(f"tournament:{name}", kwargs={"slug": public_tournament.slug, **kwargs})
        ).content
        assert b"private-contact@example.test" not in body
        assert b"Private Contact Name" not in body

    # The service never shows a cross-league match, and cancelled ones are past.
    own = TeamFactory(league=LeagueFactory(tournament=public_tournament))
    cancelled = MatchFactory(
        stage=StageFactory(league=own.league, status="open"),
        home_team=own,
        status="cancelled",
        scheduled_start=timezone.now() + timedelta(days=1),
    )
    foreign = MatchFactory(stage=StageFactory(status="open"))
    with unlogged_writes("test data: a raw import's cross-league match"):
        Match.objects.filter(pk=foreign.pk).update(home_team=own)
    # Raw imports can bypass model validation. Never display the foreign stage.
    schedule = team_schedule(own, public=True)
    assert not schedule["upcoming"] and not schedule["unscheduled"] and not schedule["past"]
    private_schedule = team_schedule(own)
    assert len(private_schedule["past"]) == 1
    assert private_schedule["past"][0].round == f"Match {cancelled.sequence}"

    # The public page hides private fields and shows times in the tournament's time zone.
    public_tournament.timezone = "Europe/Bratislava"
    public_tournament.save()
    scheduled = TeamFactory(
        league=league, mentor_email="secret@example.test", members="Private member"
    )
    run = RescueRunFactory(
        team=scheduled,
        stage=StageFactory(league=league, league_app="rescue", stage_type="line", status="open"),
        start_time=timezone.datetime(2026, 7, 1, 10, tzinfo=timezone.get_default_timezone()),
        score=1234567,
        comment="private comment",
    )
    run.map.name = "SECRET MAP"
    run.map.save()
    schedule_url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev, "team_pk": scheduled.pk},
    )
    response = client.get(schedule_url)
    assert response.status_code == 200
    for private in [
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
    response = client.get(schedule_url)  # signed out: sign in first (#570), nothing of the page
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={schedule_url}"
