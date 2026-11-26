"""Removing a selected team must not remove an event's surviving audience branches."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core import audience as aud
from core.models import TeamEvent
from core.team_events.service import publish_events, save_team_event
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

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
    tournament = TournamentFactory(timezone="UTC")
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    surviving = LeagueFactory(tournament=tournament)
    client.force_login(make_caller("host", tournament))
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=dt.UTC)
    return SimpleNamespace(
        tournament=tournament,
        league=league,
        team=team,
        surviving=surviving,
        client=client,
        data={
            "name": "Keep this interview",
            "kind": "interview",
            "starts_at": start,
            "ends_at": start + dt.timedelta(minutes=30),
            "new_room": "Room B",
        },
    )


def event_for(world, values):
    event = save_team_event(
        world.tournament,
        {**world.data, "audience": aud.from_values(values, world.tournament)},
        confirm=True,
    )
    publish_events(world.tournament, [event])
    return TeamEvent.objects.get(pk=event.pk)


def delete_team(world):
    url = reverse(
        "tournament:team_delete",
        kwargs={"slug": world.tournament.slug, "abbrev": world.league.abbrev, "pk": world.team.pk},
    )
    assert world.client.post(url).status_code == 302


@pytest.mark.parametrize("remaining", ["volunteers", "empty_volunteers", "referees", "person"])
def test_team_delete_preserves_published_event_for_surviving_mixed_audience(world, remaining):
    wanted = [f"t:{world.team.pk}"]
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

    delete_team(world)

    assert TeamEvent.objects.filter(pk=event.pk).exists()
    assert TeamEvent.objects.filter(pk=event.pk).values().get() == before
    saved = TeamEvent.objects.get(pk=event.pk)
    assert not saved.teams.exists() and not saved.leagues.exists()
    reached = aud.resolve(world.tournament, saved.audience)
    assert not reached.teams
    if remaining == "volunteers":
        assert reached.volunteers == {survivor.pk}
    elif remaining == "referees":
        assert reached.referees == {survivor.pk}
    elif remaining == "person":
        assert reached.users == {survivor.pk}
    else:
        assert f"l:volunteers:{world.surviving.pk}" in aud.to_values(saved.audience)


@pytest.mark.parametrize("legacy", [False, True])
def test_deleting_the_only_selected_team_still_removes_the_empty_event(world, legacy):
    if legacy:
        values = {k: v for k, v in world.data.items() if k != "new_room"}
        event = TeamEvent.objects.create(tournament=world.tournament, **values)
        event.teams.add(world.team)
    else:
        event = event_for(world, [f"t:{world.team.pk}"])
    delete_team(world)
    assert not TeamEvent.objects.filter(pk=event.pk).exists()


def test_surviving_selected_team_still_keeps_the_event(world):
    other = TeamFactory(league=world.surviving)
    event = event_for(world, [f"t:{world.team.pk}", f"t:{other.pk}"])
    delete_team(world)
    assert TeamEvent.objects.get(pk=event.pk).teams.get() == other


def test_league_cascade_removes_event_when_its_team_and_volunteer_group_are_both_gone(world):
    event = event_for(world, [f"t:{world.team.pk}", f"l:volunteers:{world.league.pk}"])
    world.league.delete()
    assert not TeamEvent.objects.filter(pk=event.pk).exists()


def test_revoked_role_does_not_remove_an_explicit_event_assignment(world):
    person = UserFactory()
    grant = give_permission(person, world.tournament, "soccer.committee")
    event = event_for(world, [f"t:{world.team.pk}", f"u:{person.pk}"])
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

    delete_team(world)

    assert TeamEvent.objects.filter(pk=event.pk).values().get() == before
    assert aud.resolve(world.tournament, event.audience).users == {person.pk}


def test_deleted_named_account_does_not_keep_an_empty_event(world):
    user = UserFactory()
    give_permission(user, world.tournament, "soccer.committee")
    event = event_for(world, [f"t:{world.team.pk}", f"u:{user.pk}"])
    user.delete()
    delete_team(world)
    assert not TeamEvent.objects.filter(pk=event.pk).exists()
