"""P-C20 (step-3 slice): the audience shape, resolve, describe, tree, and the event mirror."""

import datetime

import pytest

from core import audience as aud
from core.models import TeamEvent
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StaffGrantFactory,
    TeamFactory,
    VolunteerAssignmentFactory,
    VolunteerRoleFactory,
)
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(tournament):
    se = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SE", name="Soccer Entry"
    )
    sl = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SL", name="Soccer Lightweight"
    )
    rl = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL", name="Rescue Line")
    teams = {
        "se": [TeamFactory(league=se, name=f"SE{i}") for i in range(2)],
        "sl": [TeamFactory(league=sl)],
        "rl": [TeamFactory(league=rl)],
    }
    teams["se"][0].contacts.create(email="mentor@a.test", kind="mentor")
    teams["se"][0].contacts.create(email="member@a.test", kind="member")
    teams["se"][1].contacts.create(email="mentor2@a.test", kind="mentor")
    teams["rl"][0].contacts.create(email="rescue@a.test", kind="mentor")
    anna = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=anna, league=se)
    RefereeLeagueEligibilityFactory(referee=anna, league=sl)
    jonas = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=jonas, league=sl)
    lena = PersonFactory(tournament=tournament)
    VolunteerAssignmentFactory(
        person=lena, role=VolunteerRoleFactory(tournament=tournament, league=se)
    )
    general = PersonFactory(tournament=tournament)
    VolunteerAssignmentFactory(
        person=general, role=VolunteerRoleFactory(tournament=tournament, league=None)
    )
    grant = StaffGrantFactory(tournament=tournament, role="soccer.committee")
    return {
        "se": se,
        "sl": sl,
        "rl": rl,
        "teams": teams,
        "anna": anna,
        "jonas": jonas,
        "lena": lena,
        "general": general,
        "grant": grant,
    }


def test_nothing_selected_is_nobody_and_everyone_is_everybody(tournament, world):
    assert aud.resolve(tournament, aud.empty()).counts["teams"] == 0
    everyone = aud.resolve(tournament, {**aud.empty(), "everyone": True})
    c = everyone.counts
    assert c["teams"] == 4 and c["referees"] == 2 and c["volunteers"] == 2
    assert c["members"] == 1 and c["mentors"] == 3


def test_a_whole_discipline_is_its_three_sections(tournament, world):
    r = aud.resolve(tournament, {**aud.empty(), "disciplines": ["soccer"]})
    assert r.counts["teams"] == 3 and r.counts["referees"] == 2
    assert world["lena"].pk in r.volunteers and world["general"].pk not in r.volunteers
    assert world["grant"].user_id in r.users  # the soccer role holders are soccer volunteers
    assert r.counts["teams"] == 3 and r.counts["mentors"] == 2


def test_one_league_and_the_kinds_on_the_teams_section(tournament, world):
    mentors_only = {
        **aud.empty(),
        "sections": [
            {
                "kind": "teams",
                "discipline": "soccer",
                "all": False,
                "leagues": [world["se"].pk],
                "teams": [],
                "contacts": ["mentor"],
            }
        ],
    }
    r = aud.resolve(tournament, mentors_only)
    assert r.counts["teams"] == 2 and r.counts["mentors"] == 2 and r.counts["members"] == 0


def test_a_referee_is_one_value_under_every_league(tournament, world):
    both = {
        **aud.empty(),
        "sections": [
            {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [world["se"].pk, world["sl"].pk],
            }
        ],
    }
    assert aud.resolve(tournament, both).counts["referees"] == 2  # distinct people, Anna once
    one = {
        **aud.empty(),
        "sections": [
            {"kind": "referees", "discipline": "soccer", "all": False, "leagues": [world["se"].pk]}
        ],
    }
    assert aud.resolve(tournament, one).referees == {world["anna"].pk}


def test_general_volunteers_and_named_people(tournament, world):
    r = aud.resolve(
        tournament,
        {
            **aud.empty(),
            "sections": [{"kind": "volunteers", "discipline": None, "all": True}],
            "people": [world["grant"].user_id],
        },
    )
    assert r.volunteers == {world["general"].pk} and r.users == {world["grant"].user_id}


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_a_person_not_approved_is_no_recipient_even_with_a_role(tournament, world, status):
    waiting = PersonFactory(tournament=tournament, status=status)
    VolunteerAssignmentFactory(
        person=waiting, role=VolunteerRoleFactory(tournament=tournament, league=world["se"])
    )
    VolunteerAssignmentFactory(
        person=waiting, role=VolunteerRoleFactory(tournament=tournament, league=None)
    )
    for audience in (
        {**aud.empty(), "everyone": True},
        {**aud.empty(), "disciplines": ["soccer"]},
        {**aud.empty(), "sections": [{"kind": "volunteers", "discipline": None, "all": True}]},
    ):
        assert waiting.pk not in aud.resolve(tournament, audience).volunteers
    tree = aud.tree(tournament)
    assert tree[-1]["id"] == "volunteers:general" and tree[-1]["count"] == 1


def test_rows_of_other_tournaments_are_never_reached(tournament, world):
    from core.tests.factories import TournamentFactory

    other = TournamentFactory()
    TeamFactory(league=LeagueFactory(tournament=other, league_type="soccer"))
    r = aud.resolve(tournament, {**aud.empty(), "everyone": True})
    assert r.counts["teams"] == 4


def test_the_live_list_and_the_tree_carry_counts(tournament, world):
    r = aud.resolve(tournament, {**aud.empty(), "disciplines": ["soccer"]})
    assert r.lines[0].startswith("3 teams (1 members, 2 mentors)") and "2 referees" in r.lines[1]
    tree = aud.tree(tournament)
    assert (
        tree[0]["id"] == "everyone"
        and tree[-1]["id"] == "volunteers:general"
        and tree[-1]["count"] == 1
    )
    soccer = next(n for n in tree if n["id"] == "discipline:soccer")
    assert [c["id"] for c in soccer["children"]] == [
        "teams:soccer",
        "referees:soccer",
        "volunteers:soccer",
    ]
    assert [c["count"] for c in soccer["children"][0]["children"]] == [2, 1]
    assert [c["count"] for c in soccer["children"][1]["children"]] == [1, 2]
    rescue = next(n for n in tree if n["id"] == "discipline:rescue")
    assert [c["id"] for c in rescue["children"]] == [
        "teams:rescue",
        "volunteers:rescue",
    ]  # no Rescue referees


def test_from_scope_is_the_audience_of_todays_fields(tournament, world):
    assert aud.from_scope()["everyone"] is True
    got = aud.from_scope(
        disciplines=["rescue"],
        leagues=[world["se"]],
        teams=[world["teams"]["sl"][0]],
        referees=[world["anna"]],
        users=[world["grant"].user],
    )
    assert got["everyone"] is False and got["disciplines"] == ["rescue"]
    assert got["sections"][0] == {
        "kind": "teams",
        "discipline": "soccer",
        "all": False,
        "leagues": [world["se"].pk],
        "teams": [world["teams"]["sl"][0].pk],
        "contacts": ["member", "mentor"],
    }
    assert got["sections"][1]["kind"] == "referees" and got["people"] == [world["grant"].user_id]


def test_an_events_audience_mirrors_its_scope_when_saved(tournament, world):
    from core.team_events import save_team_event

    start = datetime.datetime.combine(tournament.start_date, datetime.time(10), tzinfo=datetime.UTC)
    event = save_team_event(
        tournament,
        {
            "name": "Briefing",
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "place": "Hall",
            "leagues": [world["se"]],
            "staff_referees": [world["anna"]],
            "teams": [],
        },
        confirm=True,
    )
    event = TeamEvent.objects.get(pk=event.pk)
    assert event.audience["sections"][0]["leagues"] == [world["se"].pk]
    assert event.audience["sections"][1]["people"] == [world["anna"].pk]
    assert aud.resolve(tournament, event.audience).referees == {world["anna"].pk}
