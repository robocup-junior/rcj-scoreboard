"""The team portal, the red person-change
confirmation, the page-level New team, and the editable contact kinds."""

import io
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now

from core.audience import Audience, Directory
from core.forms.audience import AudienceTree
from core.models import ContactKind
from core.teams.csv_import import parse_teams_csv
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.tests.team_contact_messaging_helpers import _contact, _edit_url, _post
from tests.helpers import get_home

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Robo Wolves")


def _slug(tournament):
    return {"slug": tournament.slug}


def _changed_person_row(contact, **extra):
    return {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new@example.test",
        **extra,
    }


def test_the_portal_card_the_red_confirmation_and_the_page_level_new_team(
    host_client, user, tournament, team
):
    # E2: the home card opens the portal of every kind of team.
    onstage = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="onstage"))
    onstage.contacts.create(email=user.email, kind="mentor")
    contact_client = Client()
    contact_client.force_login(user)
    assert f"/team/{onstage.pk}/" in get_home(contact_client).content.decode()

    # A new person with a phone asks in red, then saves with the consent cleared.
    old = now() - timedelta(days=30)
    contact = _contact(team, "old@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = _changed_person_row(contact, phone="+436601234567")
    first = host_client.post(_edit_url(team), _post(team, [row]))
    assert first.status_code == 400
    body = first.content.decode()
    assert "data-clear-old-confirm" in body and "Yes, clear them and save" in body
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.consent_at) == (
        "old@example.test",
        "+436601234567",
        old,
    )
    confirmed = host_client.post(
        _edit_url(team), {**_post(team, [row]), "contacts-0-confirm_clear_old": "on"}
    )
    assert confirmed.status_code == 302
    contact.refresh_from_db()
    assert contact.email == "new@example.test"
    assert (contact.phone, contact.discord_handle) == ("", "")
    assert contact.consent_at is None and contact.consent_by is None
    # Ticking consent for the new person needs no confirmation.
    contact = _contact(team, "old2@example.test", name="Old", phone="+436601234567")
    row = _changed_person_row(
        contact, email="new2@example.test", phone="+436609999999", consent="on"
    )
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.phone == "+436609999999" and contact.consent_at is not None

    # The page-level New team picker lists every league; an empty league has its own button.
    empty = LeagueFactory(tournament=tournament, abbrev="EMP", league_type="rescue")
    url = reverse("tournament:team_list_all", kwargs=_slug(tournament))
    body = host_client.get(url).content.decode()
    assert "data-new-team-picker" in body
    for league in (team.league, empty):
        create = reverse(
            "tournament:team_create", kwargs={**_slug(tournament), "abbrev": league.abbrev}
        )
        assert body.count(f'href="{create}?next=') >= 1
    assert "No teams in this league yet." in body
    imp = reverse("tournament:team_import", kwargs={**_slug(tournament), "abbrev": "EMP"})
    assert f'href="{imp}"' in body
    # A filter on the name hides the empty leagues.
    filtered = host_client.get(url, {"q": "Wolves"}).content.decode()
    assert "No teams in this league yet." not in filtered


def test_contact_kinds_are_seeded_edited_chosen_and_deleted(
    host_client, client_for, tournament, league, team
):
    seeded = TournamentFactory()
    assert list(seeded.contact_kinds.values_list("key", "name")) == [
        ("member", "Member"),
        ("mentor", "Mentor"),
    ]
    entries = LogEntry.objects.filter(
        content_type__model="contactkind", action=LogEntry.Action.CREATE
    ).filter(additional_data__tournament_id=seeded.pk)
    assert entries.count() == 2
    assert all(e.additional_data["source"] == "system" for e in entries)

    # Only hosts edit the kinds; the page adds a kind and refuses a clash.
    url = reverse("tournament:contact_kinds", kwargs=_slug(tournament))
    assert client_for("anon").get(url).status_code in (302, 401, 403, 404)
    assert "Member" in host_client.get(url).content.decode()
    assert host_client.post(url, {"new_name": "Coach"}).status_code == 302
    coach = tournament.contact_kinds.get(key="coach")
    assert coach.name == "Coach" and not coach.built_in
    assert host_client.post(url, {"new_name": "coach"}).status_code == 400

    # A contact can take the new kind, an unknown one is refused.
    row = {"kind": "coach", "email": "c@example.test"}
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    assert team.contacts.get().kind == "coach"
    bad = {"kind": "wizard", "email": "w@example.test"}
    assert host_client.post(_edit_url(team), _post(team, [bad])).status_code == 400

    # The audience tree follows the list, and the compose page's tree carries a sub-tick for it.
    directory = Directory(tournament)
    assert directory.contact_kinds == ("member", "mentor", "coach")
    ticked = Audience.from_values(["s:teams:soccer", "c:soccer:coach"], directory)
    assert [sec.contacts for sec in ticked.sections if sec.kind == "teams"] == [("coach",)]
    reached = Audience.from_json({"disciplines": ["soccer"]}).reached(Directory(tournament))
    assert ("coach" in reached.contacts) and len(reached.contacts["coach"]) == 1
    widget = AudienceTree(mode="full")
    widget.directory = directory
    widget.tournament = tournament
    ctx = widget.get_context("who", [], {"id": "id_who"})
    assert "Coach" in {c["label"] for c in ctx["widget"]["contacts"]}
    compose = host_client.get(reverse("tournament:mail_compose", kwargs=_slug(tournament)))
    assert 'data-label="Coach" data-kind="coach"' in compose.content.decode()

    # The page offers a new kind, and deletes only an added one.
    page = host_client.get(url).content.decode()
    deletes = {
        kind.key
        for kind in tournament.contact_kinds.all()
        if reverse("tournament:contact_kind_delete", kwargs={**_slug(tournament), "pk": kind.pk})
        in page
    }
    assert 'name="new_name"' in page and deletes == {"coach"}

    # The CSV contact kind accepts the added kind.
    text = "name,contact_kind,contact_name,contact_email\nWolves,coach,Pat,pat@example.test\n"
    parsed = parse_teams_csv(io.BytesIO(text.encode()), league)
    assert not parsed.rows[0].errors
    assert (
        parse_teams_csv(io.BytesIO(text.replace("coach", "wizard").encode()), league).rows[0].errors
    )

    # A page somebody saved over since is refused and keeps what was typed.
    token = host_client.get(url).context["token"]
    assert host_client.post(url, {"token": token, "new_name": "Parent"}).status_code == 302
    draft = {"token": token, f"name_{coach.pk}": "Trainer"}
    refused = host_client.post(url, draft)
    assert refused.status_code == 409 and refused.context["token"] == token
    assert "Trainer" in {row["kind"].name for row in refused.context["rows"]}
    coach.refresh_from_db()
    assert coach.name == "Coach"

    # Renaming keeps the key; deleting a kind in use asks where its contacts go.
    assert host_client.post(url, {f"name_{coach.pk}": "Head coach"}).status_code == 302
    coach.refresh_from_db()
    assert (coach.key, coach.name) == ("coach", "Head coach")
    assert LogEntry.objects.get_for_object(coach).count() == 2  # created, renamed
    contact = team.contacts.get()
    delete = reverse("tournament:contact_kind_delete", kwargs={**_slug(tournament), "pk": coach.pk})
    page = host_client.get(delete)
    assert page.status_code == 200 and "1 contact" in page.content.decode()
    assert 'name="move_to"' in page.content.decode()
    assert host_client.post(delete).status_code == 400
    assert host_client.post(delete, {"move_to": "abc"}).status_code == 400
    assert ContactKind.objects.filter(pk=coach.pk).exists()
    mentor = tournament.contact_kinds.get(key="mentor")
    assert host_client.post(delete, {"move_to": mentor.pk}).status_code == 302
    contact.refresh_from_db()
    assert contact.kind == "mentor" and not ContactKind.objects.filter(pk=coach.pk).exists()
    # Member and mentor cannot be deleted.
    builtin = reverse(
        "tournament:contact_kind_delete", kwargs={**_slug(tournament), "pk": mentor.pk}
    )
    assert host_client.get(builtin).status_code == 404
