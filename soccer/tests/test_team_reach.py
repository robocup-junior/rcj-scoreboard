"""Staff-only "Reach team" (#384): who sees a team's Discord and phone, and no N+1."""

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now

from core.models import TeamContact
from core.tests.factories import TeamFactory
from soccer.tests.factories import MatchFactory
from tests.facets import scenario
from tests.helpers import change, make_caller, signed_in, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

PHONE = "+436601234567"
HANDLE = "wolfpack.mentor"


@pytest.fixture
def match(tournament, league, stage):
    home = TeamFactory(league=league, name="Robo Wölfe")
    away = TeamFactory(league=league, name="Žilina Bots")
    TeamContact.objects.create(
        team=home,
        email="m@example.test",
        kind="mentor",
        name="Jürgen",
        phone=PHONE,
        discord_handle=HANDLE,
        consent_at=now(),
    )
    TeamContact.objects.create(
        team=away, email="z@example.test", phone="+421900123456", consent_at=now()
    )
    return MatchFactory(stage=stage, home_team=home, away_team=away, code="M1")


def _pages(tournament, stage, match):
    return {
        "progress": url("soccer:stage_progress", stage),
        "edit": url("soccer:match_edit", match),
        "desk": url("soccer:results_entry", tournament),
    }


@pytest.mark.parametrize("role", ["soccer.committee"])
def facet_committee_sees_reach_team(client, tournament, stage, match, role):
    signed_in(make_caller(role, tournament), client)
    for name, address in _pages(tournament, stage, match).items():
        body = client.get(address).content.decode()
        assert "Reach team" in body, name
        assert PHONE in body and f"https://wa.me/{PHONE[1:]}" in body, name
        assert HANDLE in body, name
        assert "WhatsApp Robo Wölfe mentor" in body.replace("  ", " "), name


@pytest.mark.parametrize("role", ["soccer.inspector"])
def facet_other_signed_in_users_do_not(client, tournament, stage, match, role):
    signed_in(make_caller(role, tournament), client)
    for address in _pages(tournament, stage, match).values():
        response = client.get(address)
        assert PHONE not in response.content.decode()
        assert HANDLE not in response.content.decode()


def facet_anonymous_sees_nothing(tournament, stage, match):
    client = Client()
    for address in _pages(tournament, stage, match).values():
        assert PHONE not in client.get(address, follow=True).content.decode()


def facet_assigned_referee_does_not_see_it(client, tournament, stage, match):
    change(match, scheduled_start=now())
    signed_in(make_caller("assigned_referee", tournament, match=match), client)
    response = client.get(_pages(tournament, stage, match)["edit"])
    assert PHONE not in response.content.decode()


def facet_team_schedule_never_shows_it(host_client, match):
    body = host_client.get(url("team_schedule", match.home_team)).content.decode()
    assert PHONE not in body and "Reach team" not in body


@pytest.mark.parametrize("page", ["progress"])
def facet_query_count_does_not_grow_with_matches(host_client, tournament, stage, match, page):
    address = _pages(tournament, stage, match)[page]
    host_client.get(address)
    with CaptureQueriesContext(connection) as few:
        host_client.get(address)
    for i in range(4):
        home = TeamFactory(league=stage.league, name=f"H{i}")
        away = TeamFactory(league=stage.league, name=f"A{i}")
        TeamContact.objects.create(
            team=home, email=f"h{i}@x.test", phone=f"+4366000000{i:02d}", consent_at=now()
        )
        MatchFactory(stage=stage, home_team=home, away_team=away, code=f"X{i}")
    with CaptureQueriesContext(connection) as many:
        body = host_client.get(address).content.decode()
    assert "+436600000003" in body  # the new rows were on the page
    assert len(many) == len(few)


test_team_reach = scenario("client", "tournament", "stage", "match")
