"""Held referee notices match League filters through the existing Soccer sport scope."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, TeamContact, TeamFollow
from core.notifications import optin
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("selected", ["none", "assigned_soccer", "other_soccer", "rescue"])
def test_held_referee_only_notice_uses_sport_based_league_filter(client, selected):
    now = timezone.now()
    tournament = TournamentFactory(
        timezone="UTC", start_date=now.date(), end_date=(now + dt.timedelta(days=1)).date()
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=30)
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    other_soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, league_type="rescue")
    match = MatchFactory(
        stage=StageFactory(league=soccer, status="open"),
        home_team=TeamFactory(league=soccer),
        away_team=TeamFactory(league=soccer),
        scheduled_start=now + dt.timedelta(hours=3),
        field=FieldFactory(tournament=tournament),
    )
    email = "referee@example.test"
    referee = RefereeFactory(
        tournament=tournament, person__user=None, person__email=email, active=True
    )
    assignment = MatchRefereeFactory(match=match, referee=referee, role="main")
    optin.record_optin(tournament, email, source="host")
    assert not TeamContact.objects.filter(team__league__tournament=tournament).exists()
    assert not TeamFollow.objects.filter(tournament=tournament).exists()
    plan_tournament(tournament, now - dt.timedelta(minutes=10))
    assignment.role = "assistant"
    assignment.save(update_fields=["role"])
    plan_tournament(tournament, now - dt.timedelta(minutes=5))
    client.force_login(make_caller("host", tournament))
    params = {"type": "change"}
    if selected != "none":
        params["league"] = {
            "assigned_soccer": soccer.pk,
            "other_soccer": other_soccer.pk,
            "rescue": rescue.pk,
        }[selected]
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    response = client.get(url, params)
    assert response.status_code == 200
    held = [row for row in response.context["future"] if row.source == "held"]
    if selected == "rescue":
        assert held == []
        return
    assert len(held) == 1
    row = held[0]
    assert row.to == [email] and row.team_ids == set() and row.for_referee and row.actions
    assert b"Send now" in response.content and b"Don't send" in response.content
    if selected != "none":
        assert row.league_ids == {soccer.pk, other_soccer.pk}
