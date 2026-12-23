"""The read-only reminder preflight follows the calendar's published-event boundary."""

import datetime
import json

import pytest
from django.urls import reverse

from core.fields.locations import room
from core.models import ReminderRule, TeamEvent
from core.team_events.display import public_events
from core.team_events.writes import publish_events
from core.tests.factories import TeamFactory
from tests.helpers import make_caller

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def event(tournament, league):
    start = datetime.datetime.combine(tournament.start_date, datetime.time(12), datetime.UTC)
    row = TeamEvent.objects.create(
        tournament=tournament,
        name="Unannounced jury interview",
        kind="interview",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
        public=True,
    )
    row.fields.set([room(tournament, "Room B")])
    row.teams.set([TeamFactory(league=league)])
    ReminderRule.objects.create(
        tournament=tournament,
        item_key=f"event:{row.pk}",
        reminders=[{"before": 1378}],
    )
    return row


def panel(client, tournament, event):
    response = client.get(
        reverse("tournament:calendar_reminders", kwargs={"slug": tournament.slug}),
        {"items": f"event:{event.pk}"},
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("role", ["viewer", "soccer.committee"])
def test_the_preflight_follows_the_published_boundary_of_the_calendar(
    client, schedule_viewer_for, tournament, event, role
):
    if role == "viewer":
        client = schedule_viewer_for(tournament)
    else:
        client.force_login(make_caller(role, tournament))
    editor = role == "soccer.committee"

    # A draft event's details and rules are only in the editor's preflight.
    assert public_events(tournament) == []
    data = panel(client, tournament, event)
    if editor:
        assert data["selected"] == 1
        assert data["categories"][0]["category"] == "interview"
        assert data["categories"][0]["items"][0]["name"] == event.name
        assert data["levels"][0]["rows"] == [1378]
    else:
        assert data["selected"] == 0
        assert data["categories"] == []
        assert data["levels"][0]["rows"] == []
        assert event.name not in json.dumps(data)
        assert "interview" not in json.dumps(data)
        assert "1378" not in json.dumps(data)

    # A published event is available in both.
    published_name = event.name
    publish_events(tournament, [event])
    assert [row.name for row in public_events(tournament)] == [published_name]
    data = panel(client, tournament, event)
    assert data["selected"] == 1
    assert data["categories"][0]["items"][0]["name"] == published_name
    assert data["levels"][0]["rows"] == [1378]

    # Only editors see an unpublished working name.
    event.name = "Unannounced changed jury interview"
    event.save(update_fields=["name"])
    assert [row.name for row in public_events(tournament)] == [published_name]
    data = panel(client, tournament, event)
    assert data["selected"] == 1
    assert data["categories"][0]["items"][0]["name"] == (event.name if editor else published_name)
    if not editor:
        assert event.name not in json.dumps(data)

    # The category follows the same boundary.
    event.refresh_from_db()
    event.kind = "briefing"
    event.categories = ["briefing"]
    event.save()
    data = panel(client, tournament, event)
    assert data["categories"][0]["category"] == ("briefing" if editor else "interview")
