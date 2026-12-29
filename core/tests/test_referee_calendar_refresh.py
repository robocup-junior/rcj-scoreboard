"""Show by People refreshes its own filtered data after paint and before Undo: the page sends
its query (Show by and the People filters) with every refresh."""

import datetime as dt
import json
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import PersonAvailability
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import RefereeLeagueEligibility
from soccer.tests.factories import RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    other = LeagueFactory(tournament=tournament)
    anna = RefereeFactory(
        tournament=tournament,
        person__first_name="Anna",
        person__last_name="Berg",
        experience_level="4.5",
    )
    jonas = RefereeFactory(
        tournament=tournament,
        person__first_name="Jonas",
        person__last_name="Mayer",
        experience_level="1.0",
    )
    tz = ZoneInfo(tournament.timezone)
    start = dt.datetime.combine(tournament.start_date, dt.time(8), tzinfo=tz)
    for referee in (anna, jonas):
        PersonAvailability.objects.create(
            person=referee.person, starts_at=start, ends_at=start + dt.timedelta(hours=5)
        )
        RefereeLeagueEligibility.objects.create(referee=referee, league=league)
    client.force_login(make_caller("host", tournament))
    return SimpleNamespace(
        tournament=tournament,
        anna=anna,
        jonas=jonas,
        start=start,
        client=client,
        url=reverse("tournament:calendar", kwargs={"slug": tournament.slug}),
        paint=reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        params={
            "by": "people",
            "league": [league.pk, other.pk],
            "experience": "very",
            "q": "Anna",
            "referee": [anna.pk, jonas.pk],
        },
    )


def embedded(response):
    assert response.status_code == 200
    match = re.search(
        r'<script id="cal-data" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    assert match is not None
    return json.loads(match.group(1))


def refresh(world, data, mode, **params):
    """What the page fetches after a write: its data URL with the page's query."""
    response = world.client.get(
        data["urls"]["data"],
        {**world.params, "mode": mode, **params},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    return response.json()


def test_a_referee_refresh_keeps_the_data_the_undo_target_the_mode_and_the_filters(world):
    data = embedded(world.client.get(world.url, {**world.params, "mode": "per"}))
    assert [column["name"] for column in data["tables"]] == ["Anna Berg"]
    day = world.tournament.start_date.isoformat()
    assert data["tables"][0]["windows"][day] == [[480, 780]]
    painted = world.client.post(
        data["urls"]["paint"],
        {
            "fields": [world.anna.pk],
            "dates": [day],
            "start": "10:00",
            "end": "11:00",
            "mode": "unavailable",
            "digests": json.dumps({str(world.anna.pk): data["tables"][0]["digest"]}),
        },
        HTTP_ACCEPT="application/json",
    )
    assert painted.status_code == 200 and painted.json()["ok"]
    fresh = refresh(world, data, "per")
    assert fresh["by"] == "people"
    assert fresh["mode"] == "per" and fresh["urls"]["paint"] == world.paint
    assert [column["name"] for column in fresh["tables"]] == ["Anna Berg"]
    assert fresh["tables"][0]["windows"][day] == [[480, 600], [660, 780]]
    # The list's rows come only while the list is shown.
    assert "list_html" not in fresh
    listed = refresh(world, data, "per", view="list")
    assert "data-list-day" in listed.pop("list_html") and listed.keys() == fresh.keys()
    undo = painted.json()["undo"]
    restored = world.client.post(
        fresh["urls"]["paint"],
        {key: undo[key] for key in ("fields", "mode", "digests", "snapshot")},
        HTTP_ACCEPT="application/json",
    )
    assert restored.status_code == 200 and restored.json()["ok"]
    after = refresh(world, fresh, "per")
    assert after["by"] == "people" and after["urls"]["paint"] == world.paint
    assert after["tables"][0]["windows"][day] == [[480, 780]]

    # The count mode keeps its mode, filters and paint endpoint.
    data = embedded(world.client.get(world.url, {**world.params, "mode": "count"}))
    assert data["by"] == "people" and data["mode"] == "count"
    fresh = refresh(world, data, "count")
    assert fresh["by"] == "people"
    assert fresh["mode"] == "count" and fresh["urls"]["paint"] == world.paint
    assert [column["name"] for column in fresh["tables"]] == ["Available"]
    assert not fresh["canPaint"] and fresh["matches"] == []
    assert any(event["name"] == "1" for event in fresh["events"])
