"""Per-team event batches keep the source selection's member/mentor boundaries."""

import datetime as dt

import pytest

from core import audience as aud
from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin
from core.notifications.planner import plan_tournament
from core.team_events.notify import team_event_items
from core.team_events.writes import publish_events, save_team_events
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


# One axis at a time from the baseline (league scope, members only): the kind filter is applied
# to the resolved contacts whatever the selection that reached the teams.
@pytest.mark.parametrize(
    ("scope", "kinds"),
    [
        ("league", ("member",)),
        ("league", ("mentor",)),
        ("league", ("member", "mentor")),
        ("discipline", ("member",)),
        ("everyone", ("member",)),
    ],
)
def test_published_per_team_slots_notify_only_the_selected_contact_kinds(scope, kinds):
    tournament = TournamentFactory(timezone="UTC")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    teams = [TeamFactory(league=league) for _ in range(2)]
    emails = {}
    for team in teams:
        for kind in ("member", "mentor"):
            email = f"{kind}-{team.pk}@example.test"
            team.contacts.create(email=email, kind=kind)
            optin.record_optin(tournament, email, source="host")
            emails[team.pk, kind] = email
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    selection = {
        "league": f"l:teams:{league.pk}",
        "discipline": "d:soccer",
        "everyone": "everyone",
    }[scope]
    source = aud.from_values([selection, *(f"c:soccer:{kind}" for kind in kinds)], tournament)
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=dt.UTC)
    events = save_team_events(
        tournament,
        {"name": "Interview", "kind": "interview", "new_room": "Room B", "audience": source},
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
    plan_tournament(tournament, start - dt.timedelta(hours=2))
    plan_tournament(tournament, start - dt.timedelta(minutes=10))
    expected = {emails[team.pk, kind] for team in teams for kind in kinds}
    actual = set(OutboundEmail.objects.filter(kind="reminder").values_list("to_email", flat=True))
    assert actual == expected
    scopes = {item.scope for item in team_event_items(tournament)}
    for team in teams:
        if len(kinds) == 2:
            assert ("team", team.pk) in scopes
        else:
            assert (f"team_{kinds[0]}", team.pk) in scopes
            assert ("team", team.pk) not in scopes
