"""Copy portable audience rules without people, team IDs or a broadened lost scope."""

import datetime as dt
from dataclasses import replace

import pytest

from core.audience import Audience, Directory, effective
from core.setup.copy_tournament import CopyReport, _copy_blocks, _shift, copy_setup
from core.team_events.writes import save_team_event
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def make(source, rule, name="Setup", kind="blocked"):
    start = dt.datetime.combine(source.start_date, dt.time(12), dt.UTC)
    return save_team_event(
        source,
        {
            "name": name,
            "kind": kind,
            "starts_at": start,
            "ends_at": start + dt.timedelta(minutes=30),
            "audience": rule,
        },
        confirm=True,
    )


def test_audience_rules_copy_portable_and_leave_people_and_lost_scope_behind():
    """Slow: one copy of six audience rules, with people, teams and referees to resolve."""

    source, target = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=source)  # a soccer league (the factory's default)
    LeagueFactory(tournament=source, league_type="rescue")
    person = UserFactory()
    give_permission(person, source, "soccer.inspector")
    # A league's contact kind survives, without the named people.
    rule = Audience.from_values(
        [f"l:teams:{league.pk}", "c:soccer:mentor", f"u:{person.pk}"], Directory(source)
    )
    make(source, rule, "League contact")
    # Legacy team-only heads and contact choices are preserved (all disciplines, or one).
    legacy = {}
    for discipline in (None, "soccer"):
        scope = Audience.of_scope(disciplines=[discipline])
        legacy[discipline] = replace(scope, contacts={"soccer": ("mentor",)})
        make(source, legacy[discipline], f"Legacy {discipline}")
    # A referee group remaps its league without copying named referees or volunteers.
    old_ref = RefereeFactory(tournament=source)
    RefereeLeagueEligibilityFactory(referee=old_ref, league=league)
    volunteer = PersonFactory(tournament=source, league_type="soccer")
    make(
        source,
        Audience.from_values(
            [f"l:referees:{league.pk}", f"r:{old_ref.pk}", f"v:{volunteer.pk}"], Directory(source)
        ),
        "Referee group",
        kind="briefing",
    )
    # Explicit team events and people-only events are not copied.
    team = TeamFactory(league=league)
    make(
        source,
        Audience.from_values([f"t:{team.pk}"], Directory(source)),
        "Team-specific",
        "ceremony",
    )
    make(
        source,
        Audience.from_values([f"u:{person.pk}"], Directory(source)),
        "Named person",
        "ceremony",
    )

    report = copy_setup(source, target)

    assert {e.name for e in target.team_events.all()} == {
        "League contact",
        "Legacy None",
        "Legacy soccer",
        "Referee group",
    }
    assert any("named people" in line for line in report.dropped)
    assert not target.referees.exists() and not target.people.exists()
    target_league = target.leagues.get(league_type="soccer")
    mine = TeamFactory(league=target_league)
    mine.contacts.create(kind="member", email="member@example.test")
    mine.contacts.create(kind="mentor", email="mentor@example.test")
    rescue_team = TeamFactory(league=target.leagues.get(league_type="rescue"))

    copied = target.team_events.get(name="League contact")
    reached = effective(copied).reached(Directory(target))
    assert reached.teams == {mine.pk}
    assert reached.contacts["mentor"] == {(mine.pk, "mentor@example.test")}
    assert not reached.contacts["member"] and not reached.users
    assert copied.audience["people"] == [] and not copied.staff_users.exists()
    assert source.team_events.get(name="League contact").audience == rule.to_json()

    for discipline, expected in ((None, {mine.pk, rescue_team.pk}), ("soccer", {mine.pk})):
        copied = target.team_events.get(name=f"Legacy {discipline}")
        assert copied.audience == legacy[discipline].to_json()
        reached = Audience.from_json(copied.audience).reached(Directory(target))
        assert reached.teams == expected, discipline
        assert not reached.referees and not reached.volunteers and not reached.users

    new_ref = RefereeFactory(tournament=target)
    RefereeLeagueEligibilityFactory(referee=new_ref, league=target_league)
    copied = target.team_events.get(name="Referee group")
    reached = Audience.from_json(copied.audience).reached(Directory(target))
    assert reached.referees == {new_ref.pk} and not reached.volunteers
    assert not copied.staff_referees.exists() and not copied.staff_users.exists()
    assert all(not section.get("people") for section in copied.audience["sections"])

    # A block whose only league is not copied is dropped and reported.
    lone, lone_target = TournamentFactory(), TournamentFactory()
    make(
        lone,
        Audience.from_values([f"l:teams:{LeagueFactory(tournament=lone).pk}"], Directory(lone)),
    )
    lone_report = CopyReport()
    _copy_blocks(lone, lone_target, {}, {}, _shift(lone, lone_target), lone_report)
    assert not lone_target.team_events.exists()
    assert lone_report.dropped == ["1 calendar item block(s) of leagues that are not copied"]
