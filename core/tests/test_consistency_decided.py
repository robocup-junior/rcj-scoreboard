"""Consistency fixes that carry out earlier decisions (2026-11-06): tournament time zone on every
tournament page, several Event categories, in-page confirmations that name their action."""

import datetime
import json

import pytest

from core.audience import Audience, Directory
from core.models import TeamEvent
from core.team_events.writes import save_team_event
from tests.helpers import as_edit_event, at, url

pytestmark = pytest.mark.django_db


def test_an_event_keeps_several_categories(host_client, tournament):
    from core.tests.factories import LeagueFactory, TeamFactory

    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SE")
    TeamFactory(league=league)
    start = at(tournament, 8)
    event = save_team_event(
        tournament,
        {
            "name": "Opening",
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "audience": Audience.from_values(
                [f"l:teams:{league.pk}", "s:referees:soccer"], Directory(tournament)
            ),
        },
        confirm=True,
    )
    page_url = url("team_event_edit", tournament, event)
    page = host_client.get(page_url)
    items = json.loads(page.context["form"]["items_json"].value())
    data = {
        "name": "Opening",
        "categories": ["briefing", "ceremony"],
        "audience": Audience.from_json(TeamEvent.objects.get(pk=event.pk).audience).to_values(),
        "public_present": "1",
        "scheduling": "",
        "starts_at": items[0]["start"],
        "ends_at": items[0]["end"],
    }
    response = host_client.post(page_url, as_edit_event(data))
    assert response.status_code == 302, response.context["form"].errors
    event.refresh_from_db()
    if response.status_code == 302:
        assert event.categories == ["briefing", "ceremony"]
        assert event.kind == "briefing"
