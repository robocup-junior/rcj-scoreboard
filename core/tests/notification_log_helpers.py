"""Helpers shared between tests, moved out of ``test_notifications_log``."""

import pytest
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from tests.helpers import make_caller


@pytest.fixture
def world(client):
    tournament = TournamentFactory()
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    so = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    soccer_team, rescue_team = TeamFactory(league=so), TeamFactory(league=rl)
    soccer_team.contacts.create(email="s@example.test", kind="mentor")
    rescue_team.contacts.create(email="r@example.test", kind="mentor")
    for team, email in ((soccer_team, "s@example.test"), (rescue_team, "r@example.test")):
        d = OutboundEmail.objects.create(
            tournament=tournament,
            to_email=email,
            kind="reminder",
            subject=f"for {team.name}",
            status="sent",
            payload={"recipient_sports": {team.league.league_type: True}},
        )
        d.teams.add(team)
        d.sport, d.team_name = OutboundEmail.sport_and_name([team])
        d.save(update_fields=["sport", "team_name"])
    ref = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="ref@example.test",
        kind="change",
        subject="ref",
        for_referee=True,
    )
    follow = OutboundEmail.objects.create(
        tournament=tournament, to_email="stranger@example.test", kind="follow_confirm", subject="f"
    )

    class W:
        pass

    w = W()
    w.__dict__.update(
        tournament=tournament, soccer=soccer_team, rescue=rescue_team, ref=ref, follow=follow
    )
    w.log = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    w.lookup = reverse("tournament:notification_lookup", kwargs={"slug": tournament.slug})
    return w


def login(client, kind, w):
    client.force_login(make_caller(kind, w.tournament))
