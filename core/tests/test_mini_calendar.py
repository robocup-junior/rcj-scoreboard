"""The small calendar (round 2, #553): the calendar component in window mode beside the
calendar item page and the match page. One day, 90 minutes around the item, its location
columns plus neighbours of the same group (or the Calendar items lane), the same data endpoint
cut to that day."""

import datetime
import json
import re
import zoneinfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import audience as aud
from core.locations import room
from core.team_events import save_team_event
from soccer.tests.scheduling_helpers import open_field, scheduled_match

pytestmark = pytest.mark.django_db


def _script(html, name):
    raw = re.search(rf'<script id="{name}" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def _item(tournament, name, *, day=0, hour=10, fields=()):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    date = tournament.start_date + datetime.timedelta(days=day)
    start = datetime.datetime.combine(date, datetime.time(hour), tzinfo=tz)
    return save_team_event(
        tournament,
        {
            "name": name,
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "audience": aud.from_values(["everyone"], tournament),
            "fields": list(fields),
        },
        confirm=True,
    )


def _edit_page(client, tournament, event):
    url = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk})
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


@pytest.fixture
def two_days(tournament):
    tournament.end_date = tournament.start_date + datetime.timedelta(days=1)
    tournament.save()
    return tournament


def test_an_item_with_a_location_shows_its_column_and_the_nearest_rooms(host_client, two_days):
    tournament = two_days
    rooms = [room(tournament, f"Room {c}") for c in "ABCDE"]
    item = _item(tournament, "Briefing", fields=[rooms[2]])
    same_day = _item(tournament, "Lunch talk", hour=11, fields=[rooms[3]])
    next_day = _item(tournament, "Recap", day=1, fields=[rooms[2]])

    html = _edit_page(host_client, tournament, item)
    state, data = _script(html, "cal-state"), _script(html, "cal-data")
    day = tournament.start_date.isoformat()
    # Room C, then the nearest of its group: D and B at one step, E before A at two.
    assert state["window"] == {
        "day": day,
        "from": 8 * 60 + 30,
        "to": 12 * 60,
        "tables": [r.pk for r in rooms[1:]],
        "lane": False,
    }
    assert state["day"] == day and data["window"] == day
    # The day's cut of the calendar data: every column, that day's items only.
    shown = {e["id"] for e in data["events"]}
    assert {item.pk, same_day.pk} <= shown and next_day.pk not in shown
    assert {t["id"] for t in data["tables"]} >= {r.pk for r in rooms}
    assert f'data-hide-item="event:{item.pk}"' in html


def test_an_item_without_a_location_shows_the_calendar_items_lane(host_client, two_days):
    tournament = two_days
    room(tournament, "Room A")
    item = _item(tournament, "Opening", hour=9)

    state = _script(_edit_page(host_client, tournament, item), "cal-state")
    assert state["window"] == {
        "day": tournament.start_date.isoformat(),
        "from": 7 * 60 + 30,
        "to": 11 * 60,
        "tables": [],
        "lane": True,
    }


def test_the_data_endpoint_gives_the_small_calendar_one_day(host_client, two_days):
    tournament = two_days
    first = _item(tournament, "Day one")
    second = _item(tournament, "Day two", day=1)
    url = reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    day = (tournament.start_date + datetime.timedelta(days=1)).isoformat()

    data = host_client.get(url, {"window": day}).json()
    assert data["window"] == day
    assert [e["id"] for e in data["events"]] == [second.pk]
    assert first.pk not in {e["id"] for e in data["events"]}
    assert "list_html" not in data and len(data["days"]) == 2


def test_the_match_page_is_under_schedule_with_the_small_calendar(host_client, tournament, stage):
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    url = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number})
    html = host_client.get(url).content.decode()
    active = re.findall(r'class="side-tool active"[^>]*>([^<]+)<', html)
    assert active == ["Schedule"]
    assert "Choose on the calendar" not in html
    state = _script(html, "cal-state")
    assert state["window"]["tables"][0] == field.pk and not state["window"]["lane"]
    assert f'data-hide-item="match:{match.pk}"' in html
    assert 'data-mini-bind data-start="#' in html
    # One column: the small calendar inside "Time & field", the saved schedule below it, then
    # one action row with Save first.
    time_card, saved = html.index('id="card-time"'), html.index('id="card-saved"')
    assert time_card < html.index('id="cal-app"') < saved < html.index('class="item-actions')
    assert "item-side" not in html
    actions = html[html.index('class="item-actions') :]
    assert actions.index(">Save</button>") < actions.index("Check conflicts")


def test_the_match_page_queries_stay_flat_with_more_matches(host_client, tournament, stage):
    """The small calendar builds the calendar data once: more matches cost no more queries."""
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    url = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number})

    def queries():
        with CaptureQueriesContext(connection) as ctx:
            assert host_client.get(url).status_code == 200
        return len(ctx.captured_queries)

    queries()  # warm the per-request caches the first page view fills
    few = queries()
    for _ in range(6):
        scheduled_match(stage, field=field)
    assert queries() <= few
