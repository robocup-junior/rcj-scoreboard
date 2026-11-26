"""Copy portable audience rules without people, team IDs or a broadened lost scope."""

import datetime as dt

import pytest

from core import audience, audience_readers
from core.models import StaffGrant
from core.setup.copy_tournament import CopyReport, _copy_blocks, _shift, copy_setup
from core.team_events.service import save_team_event
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    VolunteerFactory,
)
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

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


def test_league_contact_kind_survives_without_named_people():
    source, target = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=source)
    person = UserFactory()
    StaffGrant.objects.create(tournament=source, user=person, role="soccer.scorekeeper")
    rule = audience.from_values(
        [f"l:teams:{league.pk}", "c:soccer:mentor", f"u:{person.pk}"], source
    )
    make(source, rule)
    copy_setup(source, target)
    copied = target.team_events.get()
    team = TeamFactory(league=target.leagues.get())
    team.contacts.create(kind="member", email="member@example.test")
    team.contacts.create(kind="mentor", email="mentor@example.test")
    reached = audience.resolve(target, audience_readers.effective(copied))
    assert reached.teams == {team.pk}
    assert reached.contacts["mentor"] == {(team.pk, "mentor@example.test")}
    assert not reached.contacts["member"] and not reached.users
    assert copied.audience["people"] == [] and not copied.staff_users.exists()
    assert source.team_events.get().audience == rule


@pytest.mark.parametrize("discipline", [None, "soccer"])
def test_legacy_team_only_heads_and_contact_choices_are_preserved(discipline):
    source, target = TournamentFactory(), TournamentFactory()
    LeagueFactory(tournament=source, league_type="soccer")
    LeagueFactory(tournament=source, league_type="rescue")
    rule = audience.from_scope(disciplines=[discipline] if discipline else [])
    rule["contacts"] = {"soccer": ["mentor"]}
    make(source, rule)
    copy_setup(source, target)
    copied = target.team_events.get()
    assert copied.audience == rule
    teams = [TeamFactory(league=league) for league in target.leagues.all()]
    reached = audience.resolve(target, copied.audience)
    assert reached.teams == {
        team.pk for team in teams if not discipline or team.league.league_type == discipline
    }
    assert not reached.referees and not reached.volunteers and not reached.users


def test_explicit_team_events_and_people_only_events_are_not_copied():
    source, target = TournamentFactory(), TournamentFactory()
    team = TeamFactory(league=LeagueFactory(tournament=source))
    person = UserFactory()
    StaffGrant.objects.create(tournament=source, user=person, role="soccer.scorekeeper")
    make(source, audience.from_values([f"t:{team.pk}"], source), "Team-specific", "ceremony")
    make(source, audience.from_values([f"u:{person.pk}"], source), "Named person", "ceremony")
    report = copy_setup(source, target)
    assert not target.team_events.exists()
    assert any("named people" in line for line in report.dropped)


def test_a_rule_whose_only_league_is_not_copied_is_dropped_and_reported():
    source, target = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=source)
    make(source, audience.from_values([f"l:teams:{league.pk}"], source))
    report = CopyReport()
    _copy_blocks(source, target, {}, {}, _shift(source, target), report)
    assert not target.team_events.exists()
    assert report.dropped == ["1 calendar item block(s) of leagues that are not copied"]


def test_referee_group_remaps_its_league_without_copying_named_referees_or_volunteers():
    source, target = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=source)
    old_ref = RefereeFactory(tournament=source)
    RefereeLeagueEligibilityFactory(referee=old_ref, league=league)
    volunteer = VolunteerFactory(tournament=source, league_type="soccer")
    rule = audience.from_values(
        [f"l:referees:{league.pk}", f"r:{old_ref.pk}", f"v:{volunteer.pk}"], source
    )
    make(source, rule, kind="briefing")
    copy_setup(source, target)
    assert not target.referees.exists() and not target.volunteers.exists()
    new_ref = RefereeFactory(tournament=target)
    RefereeLeagueEligibilityFactory(referee=new_ref, league=target.leagues.get())
    copied = target.team_events.get()
    reached = audience.resolve(target, copied.audience)
    assert reached.referees == {new_ref.pk} and not reached.volunteers
    assert not copied.staff_referees.exists() and not copied.staff_users.exists()
    assert all(not section.get("people") for section in copied.audience["sections"])
