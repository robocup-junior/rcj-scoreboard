"""Hand-in link completion depends on delivered mail, not a queued or discarded attempt."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail_models import OutboundEmail
from core.scopes import StaffSnapshot
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.todo import TodoContext, league_todo
from rescue.materials import seed_item
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

DELIVERED = {"sent", "opened", "clicked"}


@pytest.fixture
def world(client):
    tournament = TournamentFactory(timezone="UTC")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    seed_item(league, "tdp")
    team = TeamFactory(league=league)
    team.contacts.create(email="mentor@example.test", kind="mentor")
    client.force_login(make_caller("host", tournament))
    return SimpleNamespace(tournament=tournament, league=league, team=team, client=client)


def attempt(world, status):
    now = timezone.now()
    return OutboundEmail.objects.create(
        tournament=world.tournament,
        team=world.team,
        team_name=world.team.name,
        sport="soccer",
        to_email="mentor@example.test",
        subject="Document links",
        kind=OutboundEmail.Kind.HANDIN_LINK,
        types=[OutboundEmail.Kind.HANDIN_LINK],
        status=status,
        send_after=now + dt.timedelta(hours=1),
        sent_at=now if status in DELIVERED else None,
    )


def hub_mail(world):
    response = world.client.get(reverse("materials:hub", kwargs={"slug": world.tournament.slug}))
    assert response.status_code == 200
    row = next(row for row in response.context["rows"] if row["league"].pk == world.league.pk)
    return row["mail"]


def todo(world):
    ctx = TodoContext.load(
        world.tournament, staff=StaffSnapshot(everything=True), leagues=[world.league]
    )
    return next(item for item in league_todo(world.league, ctx=ctx) if item.step == "handin_links")


@pytest.mark.parametrize("status", OutboundEmail.Status.values)
@pytest.mark.parametrize("surface", ["hub", "todo"])
def test_handin_link_delivery_status_controls_hub_and_todo(world, status, surface):
    attempt(world, status)
    delivered = status in DELIVERED
    if surface == "hub":
        actual = hub_mail(world)
        assert actual["sent"] == delivered
        assert actual["sent_count"] == int(delivered)
        assert actual["new_teams"] == ([] if delivered else [world.team.pk])
        assert (actual["sent_at"] is not None) == delivered
    else:
        assert todo(world).state == ("done" if delivered else "open")


def test_real_dont_send_action_leaves_the_team_unsent_in_hub_and_todo(world):
    row = attempt(world, "queued")
    url = reverse("tournament:mail_outgoing_action", kwargs={"slug": world.tournament.slug})
    action = {"row": f"mail-{row.pk}", "do": "dont_send"}
    confirmation = world.client.get(url, action)
    assert confirmation.status_code == 200 and row.subject.encode() in confirmation.content
    assert world.client.post(url, action).status_code == 302
    row.refresh_from_db()
    assert row.status == "dropped" and row.sent_at is None
    status = hub_mail(world)
    observed = {
        "hub_sent": status["sent"],
        "hub_sent_count": status["sent_count"],
        "hub_new_teams": status["new_teams"],
        "todo": todo(world).state,
    }
    assert observed == {
        "hub_sent": False,
        "hub_sent_count": 0,
        "hub_new_teams": [world.team.pk],
        "todo": "open",
    }
