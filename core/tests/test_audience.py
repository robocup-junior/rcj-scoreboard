"""The audience: whom it reaches, the live list's lines, and the mirror of the scope columns."""

import datetime

import pytest

from core.audience import Audience, Directory
from core.models import TeamEvent
from core.tests.audience_helpers import build_world
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
)
from tests.helpers import scope_audience
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)


@pytest.fixture
def tournament(world):
    return world["tournament"]


@pytest.mark.sweep
def test_nothing_selected_is_nobody_and_everyone_is_everybody(tournament, world):
    TeamFactory(league=LeagueFactory(league_type="soccer"))  # another tournament's: never reached
    assert Audience().reached(Directory(tournament)).counts["teams"] == 0
    everyone = Audience.from_json({"everyone": True}).reached(Directory(tournament))
    c = everyone.counts
    assert c["teams"] == 4 and c["referees"] == 2 and c["volunteers"] == 2
    assert c["members"] == 1 and c["mentors"] == 3


@pytest.mark.sweep
@pytest.mark.parametrize("status", ["applied", "declined"])
def test_a_person_not_approved_is_no_recipient_even_with_a_role(tournament, world, status):
    waiting = PersonFactory(tournament=tournament, status=status)
    RoleAssignmentFactory(
        person=waiting, role=RoleFactory(tournament=tournament, league=world["se"])
    )
    RoleAssignmentFactory(person=waiting, role=RoleFactory(tournament=tournament, league=None))
    for audience in (
        Audience.from_json({"everyone": True}),
        Audience.from_json({"disciplines": ["soccer"]}),
        Audience.from_json({"sections": [{"kind": "volunteers", "discipline": None, "all": True}]}),
    ):
        assert waiting.pk not in audience.reached(Directory(tournament)).volunteers


def test_the_live_list_carries_counts(tournament, world):
    r = Audience.from_json({"disciplines": ["soccer"]}).reached(Directory(tournament))
    assert r.lines[0].startswith("3 teams (1 member, 2 mentors)") and "2 referees" in r.lines[1]
    assert world["lena"].pk in r.volunteers and world["general"].pk not in r.volunteers
    assert world["grant"].user_id in r.users  # the soccer role holders are soccer volunteers


def test_the_audience_of_scope_columns(tournament, world):
    assert Audience.of_scope().everyone is True
    got = Audience.of_scope(
        disciplines=["rescue"],
        leagues={world["se"].pk: "soccer"},
        teams={world["teams"]["sl"][0].pk: "soccer", world["teams"]["rl"][0].pk: "rescue"},
        referees=[world["anna"].pk],
        users=[world["grant"].user_id],
    )
    assert got.to_json() == {
        "everyone": False,
        "disciplines": ["rescue"],
        "sections": [
            {
                "kind": "teams",
                "discipline": "soccer",
                "all": False,
                "leagues": [world["se"].pk],
                "teams": [world["teams"]["sl"][0].pk],
                "contacts": ["member", "mentor"],
            },
            {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": [world["anna"].pk],
            },
        ],
        "people": [world["grant"].user_id],
        "teams_only": True,
    }
    # A row that is gone names nothing, but its scope does not widen to everyone.
    gone = Audience.of_scope(leagues={1: None})
    assert not gone.everyone and gone.is_empty


@pytest.mark.sweep
def test_an_events_audience_mirrors_its_scope_when_saved(tournament, world):
    from core.team_events.writes import save_team_event

    start = datetime.datetime.combine(tournament.start_date, datetime.time(10), tzinfo=datetime.UTC)
    event = save_team_event(
        tournament,
        {
            "name": "Briefing",
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "audience": scope_audience(leagues=[world["se"]], staff_referees=[world["anna"]]),
        },
        confirm=True,
    )
    event = TeamEvent.objects.get(pk=event.pk)
    assert event.audience["sections"][0]["leagues"] == [world["se"].pk]
    assert event.audience["sections"][1]["people"] == [world["anna"].pk]
    assert Audience.from_json(event.audience).reached(Directory(tournament)).referees == {
        world["anna"].pk
    }
