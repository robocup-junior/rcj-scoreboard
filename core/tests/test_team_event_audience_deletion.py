"""Removing a selected team must not remove an event's surviving audience branches."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.audience import Audience, Directory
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
from tests.helpers import give_permission, make_caller, permission_assignments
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
        {**world.data, "audience": Audience.from_values(values, Directory(world.tournament))},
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
        reached = Audience.from_json(saved.audience).reached(Directory(world.tournament))
        assert not reached.teams, remaining
        if remaining == "volunteers":
            assert reached.volunteers == {survivor.pk}
        elif remaining == "referees":
            assert reached.referees == {survivor.pk}
        elif remaining == "person":
            assert reached.users == {survivor.pk}
        else:
            assert (
                f"l:volunteers:{world.surviving.pk}"
                in Audience.from_json(saved.audience).to_values()
            )


@pytest.mark.sweep
def test_what_survives_a_team_delete_and_what_does_not(world):
    # Deleting the only selected team removes the empty event, whether or not it was saved with
    # an audience tree.
    for legacy in (False, True):
        team = new_team(world)
        if legacy:
            event = TeamEvent.objects.create(tournament=world.tournament, **world.data)
            event.teams.add(team)
        else:
            event = event_for(world, [f"t:{team.pk}"])
        delete_team(world, team)
        assert not TeamEvent.objects.filter(pk=event.pk).exists(), legacy

    # A surviving selected team still keeps the event.
    team, other = new_team(world), new_team(world, world.surviving)
    event = event_for(world, [f"t:{team.pk}", f"t:{other.pk}"])
    delete_team(world, team)
    assert TeamEvent.objects.get(pk=event.pk).teams.get() == other

    # A deleted named account does not keep an empty event.
    team, user = new_team(world), UserFactory()
    give_permission(user, world.tournament, "soccer.committee")
    event = event_for(world, [f"t:{team.pk}", f"u:{user.pk}"])
    user.delete()
    delete_team(world, team)
    assert not TeamEvent.objects.filter(pk=event.pk).exists()

    # A revoked role does not remove an explicit event assignment.
    team, person = new_team(world), UserFactory()
    grant = give_permission(person, world.tournament, "soccer.committee")
    event = event_for(world, [f"t:{team.pk}", f"u:{person.pk}"])
    before = TeamEvent.objects.filter(pk=event.pk).values().get()
    # Unticked on Everyone: the row posts no roles against the one it showed.
    row = grant.person
    assign = reverse("tournament:people_inline_assign", kwargs={"slug": world.tournament.slug})
    response = world.client.post(
        assign,
        {
            "row": [row.pk],
            f"row_type_{row.pk}": row.league_type,
            f"shown_{row.pk}": ["soccer.committee"],
        },
    )
    assert response.status_code == 302
    assert not permission_assignments(world.tournament, person).exists()
    assert event.staff_users.filter(pk=person.pk).exists()
    delete_team(world, team)
    assert TeamEvent.objects.filter(pk=event.pk).values().get() == before
    assert Audience.from_json(event.audience).reached(Directory(world.tournament)).users == {
        person.pk
    }

    # A league cascade removes the event when its team and volunteer group are both gone.
    gone = LeagueFactory(tournament=world.tournament)
    team = TeamFactory(league=gone)
    event = event_for(world, [f"t:{team.pk}", f"l:volunteers:{gone.pk}"])
    gone.delete()
    assert not TeamEvent.objects.filter(pk=event.pk).exists()
