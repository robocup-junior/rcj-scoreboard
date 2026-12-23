"""Copy portable audience rules without people, team IDs or a broadened lost scope."""

import datetime as dt

import pytest

from core import audience, audience_readers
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
    rule = audience.from_values(
        [f"l:teams:{league.pk}", "c:soccer:mentor", f"u:{person.pk}"], source
    )
    make(source, rule, "League contact")
    # Legacy team-only heads and contact choices are preserved (all disciplines, or one).
    legacy = {}
    for discipline in (None, "soccer"):
        legacy[discipline] = audience.from_scope(disciplines=[discipline] if discipline else [])
        legacy[discipline]["contacts"] = {"soccer": ["mentor"]}
        make(source, legacy[discipline], f"Legacy {discipline}")
    # A referee group remaps its league without copying named referees or volunteers.
    old_ref = RefereeFactory(tournament=source)
    RefereeLeagueEligibilityFactory(referee=old_ref, league=league)
    volunteer = PersonFactory(tournament=source, league_type="soccer")
    make(
        source,
        audience.from_values(
            [f"l:referees:{league.pk}", f"r:{old_ref.pk}", f"v:{volunteer.pk}"], source
        ),
        "Referee group",
        kind="briefing",
    )
    # Explicit team events and people-only events are not copied.
    team = TeamFactory(league=league)
    make(source, audience.from_values([f"t:{team.pk}"], source), "Team-specific", "ceremony")
    make(source, audience.from_values([f"u:{person.pk}"], source), "Named person", "ceremony")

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
    reached = audience.resolve(target, audience_readers.effective(copied))
    assert reached.teams == {mine.pk}
    assert reached.contacts["mentor"] == {(mine.pk, "mentor@example.test")}
    assert not reached.contacts["member"] and not reached.users
    assert copied.audience["people"] == [] and not copied.staff_users.exists()
    assert source.team_events.get(name="League contact").audience == rule

    for discipline, expected in ((None, {mine.pk, rescue_team.pk}), ("soccer", {mine.pk})):
        copied = target.team_events.get(name=f"Legacy {discipline}")
        assert copied.audience == legacy[discipline]
        reached = audience.resolve(target, copied.audience)
        assert reached.teams == expected, discipline
        assert not reached.referees and not reached.volunteers and not reached.users

    new_ref = RefereeFactory(tournament=target)
    RefereeLeagueEligibilityFactory(referee=new_ref, league=target_league)
    copied = target.team_events.get(name="Referee group")
    reached = audience.resolve(target, copied.audience)
    assert reached.referees == {new_ref.pk} and not reached.volunteers
    assert not copied.staff_referees.exists() and not copied.staff_users.exists()
    assert all(not section.get("people") for section in copied.audience["sections"])


def test_a_rule_whose_only_league_is_not_copied_is_dropped_and_reported():
    """Slow: builds a league and a block with its audience rule."""

    source, target = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=source)
    make(source, audience.from_values([f"l:teams:{league.pk}"], source))
    report = CopyReport()
    _copy_blocks(source, target, {}, {}, _shift(source, target), report)
    assert not target.team_events.exists()
    assert report.dropped == ["1 calendar item block(s) of leagues that are not copied"]
