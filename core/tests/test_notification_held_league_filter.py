"""League-filtered Outgoing mail keeps relevant held notices and their actions."""

import datetime as dt
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings
from core.notifications import optin
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("league_filter", ["none", "matching", "unrelated"])
def test_held_change_keeps_its_league_filter_and_action_links(client, league_filter):
    now = timezone.now()
    tournament = TournamentFactory(
        timezone="UTC", start_date=now.date(), end_date=(now + dt.timedelta(days=1)).date()
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=30)
    league = LeagueFactory(tournament=tournament)
    other = LeagueFactory(tournament=tournament)
    home = TeamFactory(league=league)
    email = "mentor@example.test"
    home.contacts.create(email=email, kind="mentor")
    optin.record_optin(tournament, email, source="host")
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=home,
        away_team=TeamFactory(league=league),
        scheduled_start=now + dt.timedelta(hours=3),
        field=FieldFactory(tournament=tournament),
    )
    plan_tournament(tournament, now - dt.timedelta(minutes=10))
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(tournament, now - dt.timedelta(minutes=5))
    client.force_login(make_caller("host", tournament))
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    params = {"type": "change"}
    if league_filter != "none":
        params["league"] = league.pk if league_filter == "matching" else other.pk
    response = client.get(url, params)
    assert response.status_code == 200
    held = [row for row in response.context["future"] if row.source == "held"]
    if league_filter == "unrelated":
        assert held == []
        return
    assert len(held) == 1
    row = held[0]
    assert row.to == [email] and row.team_ids == {home.pk} and row.actions
    if league_filter == "matching":
        assert row.league_ids == {league.pk}
    action_url = reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug})
    for action in ("send_now", "dont_send"):
        link = f"{action_url}?row={quote(row.key, safe='')}&amp;do={action}"
        assert link.encode() in response.content
        confirmation = client.get(action_url, {"row": row.key, "do": action})
        assert confirmation.status_code == 200
        assert email.encode() in confirmation.content
