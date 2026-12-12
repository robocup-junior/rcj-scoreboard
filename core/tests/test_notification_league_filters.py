"""League-filtered Outgoing mail keeps relevant held notices and their actions."""

import datetime as dt
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing, OutboundEmail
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


@pytest.mark.parametrize("selected", ["none", "matching", "unrelated"])
def test_scheduled_fixed_team_mailing_matches_league_and_keeps_actions(client, selected):
    tournament = TournamentFactory(timezone="UTC")
    league = LeagueFactory(tournament=tournament)
    other = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    host = make_caller("host", tournament)
    client.force_login(host)
    mailing = Mailing.objects.create(
        tournament=tournament,
        subject="Scheduled document notice",
        fixed=True,
        fixed_recipients=[{"email": "mentor@example.test", "team_id": team.pk}],
        send_at=timezone.now() + dt.timedelta(hours=3),
        status="scheduled",
        created_by=host,
    )
    before = Mailing.objects.filter(pk=mailing.pk).values().get()
    params = {"type": "compose"}
    if selected != "none":
        params["league"] = league.pk if selected == "matching" else other.pk
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    response = client.get(url, params)
    assert response.status_code == 200
    rows = [row for row in response.context["future"] if row.source == "mailing"]
    if selected == "unrelated":
        assert rows == []
    else:
        assert len(rows) == 1
        row = rows[0]
        assert row.key == f"mailing-{mailing.pk}" and row.team_ids == {team.pk} and row.actions
        if selected == "matching":
            assert row.league_ids == {league.pk}
        action_url = reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug})
        for action in ("send_now", "dont_send"):
            link = f"{action_url}?row={quote(row.key, safe='')}&amp;do={action}"
            assert link.encode() in response.content
            confirmation = client.get(action_url, {"row": row.key, "do": action})
            assert confirmation.status_code == 200
            assert mailing.subject.encode() in confirmation.content
    assert Mailing.objects.filter(pk=mailing.pk).values().get() == before
    assert not OutboundEmail.objects.filter(tournament=tournament).exists()
