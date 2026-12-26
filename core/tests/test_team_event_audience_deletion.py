"""Removing a selected team must not remove an event's surviving audience branches."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core import audience as aud
from core.models import TeamEvent
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory
from tests.helpers import give_permission, make_caller
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_base():
    tournament = TournamentFactory(timezone="UTC")
    league = LeagueFactory(tournament=tournament)
    surviving = LeagueFactory(tournament=tournament)
    host = make_caller("host", tournament)
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=dt.UTC)
    data = {
        "name": "Keep this interview",
        "kind": "interview",
        "starts_at": start,
        "ends_at": start + dt.timedelta(minutes=30),
    }
    return SimpleNamespace(
        tournament=tournament, league=league, surviving=surviving, host=host, data=data
    )


base = module_world(build_base)


@pytest.fixture
def world(base, client):
    client.force_login(base.host)
    base.client = client
    return base


def new_team(world, league=None):
    return TeamFactory(league=league or world.league)


def event_for(world, values):
    event = save_team_event(
        world.tournament,
        {**world.data, "audience": aud.from_values(values, world.tournament)},
        confirm=True,
    )
    publish_events(world.tournament, [event])
    return TeamEvent.objects.get(pk=event.pk)


def delete_team(world, team):
    url = reverse(
        "tournament:team_delete",
        kwargs={"slug": world.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    assert world.client.post(url).status_code == 302


def test_team_delete_preserves_published_event_for_surviving_mixed_audience(world):
    for remaining in ("volunteers", "empty_volunteers", "referees", "person"):
        team = new_team(world)
        wanted = [f"t:{team.pk}"]
        if remaining in ("volunteers", "empty_volunteers"):
            role = RoleFactory(tournament=world.tournament, league=world.surviving)
            survivor = None
            if remaining == "volunteers":
                survivor = PersonFactory(tournament=world.tournament)
                RoleAssignmentFactory(person=survivor, role=role)
            wanted.append(f"l:volunteers:{world.surviving.pk}")
        elif remaining == "referees":
            survivor = RefereeFactory(tournament=world.tournament, active=True)
            RefereeLeagueEligibilityFactory(referee=survivor, league=world.surviving)
            wanted.append(f"l:referees:{world.surviving.pk}")
        else:
            survivor = UserFactory()
            give_permission(survivor, world.tournament, "soccer.committee")
            wanted.append(f"u:{survivor.pk}")
        event = event_for(world, wanted)
        before = TeamEvent.objects.filter(pk=event.pk).values().get()

        delete_team(world, team)

        assert TeamEvent.objects.filter(pk=event.pk).exists(), remaining
        assert TeamEvent.objects.filter(pk=event.pk).values().get() == before, remaining
        saved = TeamEvent.objects.get(pk=event.pk)
        assert not saved.teams.exists() and not saved.leagues.exists(), remaining
        reached = aud.resolve(world.tournament, saved.audience)
        assert not reached.teams, remaining
        if remaining == "volunteers":
            assert reached.volunteers == {survivor.pk}
        elif remaining == "referees":
            assert reached.referees == {survivor.pk}
        elif remaining == "person":
            assert reached.users == {survivor.pk}
        else:
            assert f"l:volunteers:{world.surviving.pk}" in aud.to_values(saved.audience)
