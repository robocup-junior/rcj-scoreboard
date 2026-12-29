"""League-filtered Outgoing mail keeps relevant held notices and their actions."""

import datetime as dt
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing, OutboundEmail
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def test_scheduled_fixed_team_mailing_matches_league_and_keeps_actions(client):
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
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    action_url = reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug})
    for selected in ("none", "matching", "unrelated"):
        params = {"type": "compose"}
        if selected != "none":
            params["league"] = league.pk if selected == "matching" else other.pk
        response = client.get(url, params)
        assert response.status_code == 200, selected
        rows = [row for row in response.context["future"] if row.source == "mailing"]
        if selected == "unrelated":
            assert rows == []
            continue
        assert len(rows) == 1, selected
        row = rows[0]
        assert row.key == f"mailing-{mailing.pk}" and row.team_ids == {team.pk} and row.actions
        if selected == "matching":
            assert row.league_ids == {league.pk}
            for action in ("send_now", "dont_send"):
                link = f"{action_url}?row={quote(row.key, safe='')}&amp;do={action}"
                assert link.encode() in response.content, (selected, action)
                confirmation = client.get(action_url, {"row": row.key, "do": action})
                assert confirmation.status_code == 200
                assert mailing.subject.encode() in confirmation.content
    assert Mailing.objects.filter(pk=mailing.pk).values().get() == before
    assert not OutboundEmail.objects.filter(tournament=tournament).exists()
