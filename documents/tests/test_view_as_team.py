"""View as team: staff open a team's portal and act as the team, under a banner."""

from datetime import UTC, datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    add_member,
    make_rescue_league,
)
from documents.deadlines import AOE_VALUE
from documents.models import Submission
from documents.tests.factories import (
    REQUIRED_TEXT_QUESTION,
    DocumentFactory,
    SubmissionFactory,
    portal_answer,
    portal_home_url,
    portal_submit,
    team_contact,
    team_document_url,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

_BANNER = "You are viewing as {team}. Anything you do here is saved for {team} and recorded as you."


def _host(tournament):
    return add_member(tournament, TournamentMembership.Role.HOST)


def build():
    """A rescue team with a contact and a one-question document it has a draft of."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    blocks = [{"block_id": "b1", "title": "Block", "questions": [dict(REQUIRED_TEXT_QUESTION)]}]
    document = DocumentFactory(league=league, blocks=blocks)
    team = TeamFactory(league=league)
    SubmissionFactory(team=team, document=document)
    return tournament, team, team_contact(team), team_document_url(tournament, team)


world = module_world(build)


def _save(client, url, value):
    return portal_answer(client, url + "answer/", "q_text", value)


def _submit(client, url):
    return portal_submit(client, url + "submit/")


def test_a_contact_writes_as_the_team_and_staff_view_and_write_as_it_under_a_banner(client, world):
    tournament, team, contact, url = world
    client.force_login(contact)
    resp = client.get(url)
    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode()
    assert resp.context["view_as_team"] is None
    assert _save(client, url, "hello").status_code == 200
    assert _submit(client, url).status_code == 200
    assert not LogEntry.objects.filter(additional_data__as_team=True).exists()
    entry = LogEntry.objects.filter(additional_data__source="portal").first()
    assert entry is not None and entry.actor == contact
    assert Submission.objects.get(team=team).versions.get().saved_by is None

    twin = _host(tournament)
    team.contacts.create(email=twin.email, kind="member")
    client.force_login(twin)
    resp = client.get(url)
    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode(), "a host who is a contact is the team"

    host = _host(tournament)
    client.force_login(host)
    resp = client.get(url)
    assert resp.status_code == 200
    assert _BANNER.format(team=team.name) in resp.content.decode()
    assert resp.context["view_as_team"]["team"] == team
    assert "Closed for teams" not in resp.content.decode()
    home = portal_home_url(tournament, team)
    assert "You are using your signed-in account." not in client.get(home).content.decode()

    back = reverse("documents:hub", kwargs={"slug": tournament.slug})
    resp = client.get(url, {"next": back})
    assert resp.context["view_as_team"]["back_url"] == back
    assert client.get(home).context["view_as_team"]["back_url"] == back
    resp = client.get(url, {"next": "https://evil.example/x"})
    assert resp.context["view_as_team"]["back_url"] != "https://evil.example/x"
    slug = tournament.slug
    cases = {
        reverse("tournament:team_list_all", kwargs={"slug": slug}): "Teams",
        reverse("cabinet:team", kwargs={"slug": slug, "team_pk": team.pk}): "Cabinet",
        reverse("documents:hub", kwargs={"slug": slug}): "Documents",
    }
    for back, label in cases.items():
        client.get(url, {"next": back})
        html = client.get(url).content.decode()
        assert f'<a href="{back}">Back to {label}</a>' in html, back

    assert _save(client, url, "by host").status_code == 200
    assert _submit(client, url).status_code == 200
    entries = LogEntry.objects.filter(additional_data__as_team=True)
    assert entries.exists()
    for entry in entries:
        assert entry.actor == host
        assert entry.additional_data["as_team"] is True
        assert entry.additional_data["team"] == team.pk
        assert entry.additional_data["source"] == "portal"
    submission = Submission.objects.get(team=team)
    assert submission.answers == {"q_text": "by host"}
    assert submission.versions.order_by("pk").last().saved_by == host

    # The banner names the deadline in the zone the host set it in.
    submission.document.deadline_zone = AOE_VALUE
    submission.document.save(update_fields=["deadline_zone"])
    submission.deadline = datetime(2026, 11, 8, 11, 59, tzinfo=UTC)
    submission.save()
    html = client.get(url).content.decode()
    line = html.split("Closed for teams since ")[1].split("</div>")[0]
    assert ">Sat 7 Nov 23:59 AoE</span>." in line
    assert _save(client, url, "late").status_code == 200
    assert _submit(client, url).status_code == 200
    submission = Submission.objects.get(team=team)
    assert submission.late is True, "a host's late submission is marked late"
    assert submission.answers == {"q_text": "late"}
