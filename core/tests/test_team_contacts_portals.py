"""Contacts, team identity, private-link revocation and safe team timelines."""

import pytest
from django.core import mail
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import OutboundEmail, TeamContact
from core.teams.contacts import legacy_contacts, linked_teams, parse_contact_lines
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from core.tests.team_contact_messaging_helpers import _edit_url
from tests.helpers import pick_rows, team_edit_token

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
    assert all(
        f"/team/{row.team_id}/" in url for row in shared_emails for url in row.click_map.values()
    )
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
