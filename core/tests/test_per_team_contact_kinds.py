"""Per-team event batches keep the source selection's member/mentor boundaries."""

import datetime as dt

import pytest

from core.audience import Audience, Directory
from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin
from core.notifications.planner import plan_tournament
from core.team_events.notify import team_event_items
from core.team_events.writes import publish_events, save_team_events
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _plan_slots(tournament, teams, selection, kinds):
    """Publish a per-team slot for each team, selected by ``selection`` with the contact ``kinds``
    ticked. Returns the first slot's start."""
    source = Audience.from_values(
        [selection, *(f"c:soccer:{kind}" for kind in kinds)], Directory(tournament)
    )
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=dt.UTC)
    events = save_team_events(
        tournament,
        {"name": "Interview", "kind": "interview", "audience": source},
        [
            {
                "start": start + dt.timedelta(minutes=15 * index),
                "end": start + dt.timedelta(minutes=15 * index + 10),
                "team": team,
                "tables": [],
            }
            for index, team in enumerate(teams)
        ],
        confirm=True,
    )
    publish_events(tournament, events)
    return start


def _team_pair(tournament, league, emails):
    teams = [TeamFactory(league=league) for _ in range(2)]
    for team in teams:
        for kind in ("member", "mentor"):
            email = f"{kind}-{team.pk}@example.test"
            team.contacts.create(email=email, kind=kind)
            optin.record_optin(tournament, email, source="host")
            emails[team.pk, kind] = email
    return teams


# One axis at a time from the baseline (league scope, members only): the kind filter is applied
# to the resolved contacts whatever the selection that reached the teams. One tournament holds a
# league per kind choice and the "everyone" scope runs last; each case's reminders are told apart
# by the addresses of its teams.
def test_published_per_team_slots_notify_only_the_selected_contact_kinds():
    tournament = TournamentFactory(timezone="UTC")
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    emails = {}
    cases = []
    for kinds in (("member",), ("mentor",), ("member", "mentor")):
        league = LeagueFactory(tournament=tournament, league_type="soccer")
        teams = _team_pair(tournament, league, emails)
        start = _plan_slots(tournament, teams, f"l:teams:{league.pk}", kinds)
        cases.append((teams, kinds))
    plan_tournament(tournament, start - dt.timedelta(hours=2))
    plan_tournament(tournament, start - dt.timedelta(minutes=10))
    actual = set(OutboundEmail.objects.filter(kind="reminder").values_list("to_email", flat=True))
    assert actual == {
        emails[team.pk, kind] for teams, kinds in cases for team in teams for kind in kinds
    }
    scopes = {item.scope for item in team_event_items(tournament)}
    for teams, kinds in cases:
        for team in teams:
            if len(kinds) == 2:
                assert ("team", team.pk) in scopes
            else:
                assert (f"team_{kinds[0]}", team.pk) in scopes
                assert ("team", team.pk) not in scopes

    # The "everyone" scope applies the same filter.
    everyone = TournamentFactory(timezone="UTC")
    NotificationSettings.objects.create(tournament=everyone, enabled=True)
    teams = _team_pair(everyone, LeagueFactory(tournament=everyone, league_type="soccer"), emails)
    start = _plan_slots(everyone, teams, "everyone", ("member",))
    plan_tournament(everyone, start - dt.timedelta(hours=2))
    plan_tournament(everyone, start - dt.timedelta(minutes=10))
    sent = OutboundEmail.objects.filter(tournament=everyone, kind="reminder")
    assert set(sent.values_list("to_email", flat=True)) == {emails[t.pk, "member"] for t in teams}
