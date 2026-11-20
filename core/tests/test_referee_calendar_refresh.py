"""The referee calendar refreshes its own filtered data after paint and before Undo."""

import datetime as dt
import json
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import RefereeAvailability, RefereeLeagueEligibility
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
        RefereeAvailability.objects.create(
            referee=referee, starts_at=start, ends_at=start + dt.timedelta(hours=5)
        )
        RefereeLeagueEligibility.objects.create(referee=referee, league=league)
    client.force_login(make_caller("host", tournament))
    return SimpleNamespace(
        tournament=tournament,
        anna=anna,
        jonas=jonas,
        start=start,
        client=client,
        url=reverse("tournament:calendar_referees", kwargs={"slug": tournament.slug}),
        paint=reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        params={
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


def assert_filters(world, data, mode):
    query = parse_qs(urlsplit(data["urls"]["data"]).query)
    assert query["mode"] == [mode]
    for key, value in world.params.items():
        expected = [str(item) for item in value] if isinstance(value, list) else [value]
        assert query[key] == expected


def test_referee_paint_refresh_keeps_referee_data_and_undo_target(world):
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
    refreshed = world.client.get(data["urls"]["data"], HTTP_ACCEPT="application/json")
    assert refreshed.status_code == 200
    fresh = refreshed.json()
    assert fresh.get("personMode") is True
    assert fresh["mode"] == "per" and fresh["urls"]["paint"] == world.paint
    assert [column["name"] for column in fresh["tables"]] == ["Anna Berg"]
    assert fresh["tables"][0]["windows"][day] == [[480, 600], [660, 780]]
    assert_filters(world, fresh, "per")
    assert "list_html" in fresh
    undo = painted.json()["undo"]
    restored = world.client.post(
        fresh["urls"]["paint"],
        {key: undo[key] for key in ("fields", "mode", "digests", "snapshot")},
        HTTP_ACCEPT="application/json",
    )
    assert restored.status_code == 200 and restored.json()["ok"]
    after = world.client.get(fresh["urls"]["data"], HTTP_ACCEPT="application/json").json()
    assert after["personMode"] and after["urls"]["paint"] == world.paint
    assert after["tables"][0]["windows"][day] == [[480, 780]]


def test_referee_count_refresh_keeps_mode_filters_and_paint_endpoint(world):
    data = embedded(world.client.get(world.url, {**world.params, "mode": "count"}))
    assert data["personMode"] and data["mode"] == "count"
    response = world.client.get(data["urls"]["data"], HTTP_ACCEPT="application/json")
    assert response.status_code == 200
    fresh = response.json()
    assert fresh.get("personMode") is True
    assert fresh["mode"] == "count" and fresh["urls"]["paint"] == world.paint
    assert [column["name"] for column in fresh["tables"]] == ["Available"]
    assert not fresh["canPaint"] and fresh["matches"] == []
    assert any(event["name"] == "1" for event in fresh["events"])
    assert_filters(world, fresh, "count")
