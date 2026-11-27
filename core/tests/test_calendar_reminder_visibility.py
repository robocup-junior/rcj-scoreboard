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

pytestmark = pytest.mark.django_db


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


def panel(client, tournament, event, role, schedule_viewer_for):
    if role == "viewer":
        client = schedule_viewer_for(tournament)
    else:
        client.force_login(make_caller(role, tournament))
    response = client.get(
        reverse("tournament:calendar_reminders", kwargs={"slug": tournament.slug}),
        {"items": f"event:{event.pk}"},
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("role", ["viewer", "soccer.committee"])
def test_draft_event_details_and_rules_are_only_in_the_editor_preflight(
    client, schedule_viewer_for, tournament, event, role
):
    assert public_events(tournament) == []

    data = panel(client, tournament, event, role, schedule_viewer_for)

    if role == "soccer.committee":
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


@pytest.mark.parametrize("role", ["viewer", "soccer.committee"])
def test_published_event_is_available_in_both_preflights(
    client, schedule_viewer_for, tournament, event, role
):
    publish_events(tournament, [event])
    assert [row.name for row in public_events(tournament)] == [event.name]

    data = panel(client, tournament, event, role, schedule_viewer_for)

    assert data["selected"] == 1
    assert data["categories"][0]["items"][0]["name"] == event.name
    assert data["levels"][0]["rows"] == [1378]


@pytest.mark.parametrize("role", ["viewer", "soccer.committee"])
def test_only_editors_see_an_unpublished_working_name_in_preflight(
    client, schedule_viewer_for, tournament, event, role
):
    published_name = event.name
    publish_events(tournament, [event])
    event.name = "Unannounced changed jury interview"
    event.save(update_fields=["name"])
    assert [row.name for row in public_events(tournament)] == [published_name]

    data = panel(client, tournament, event, role, schedule_viewer_for)

    assert data["selected"] == 1
    expected = event.name if role == "soccer.committee" else published_name
    assert data["categories"][0]["items"][0]["name"] == expected
    if role == "viewer":
        assert event.name not in json.dumps(data)


@pytest.mark.parametrize("role", ["viewer", "soccer.committee"])
def test_preflight_category_follows_the_same_published_boundary(
    client, schedule_viewer_for, tournament, event, role
):
    publish_events(tournament, [event])
    event.refresh_from_db()
    event.kind = "briefing"
    event.categories = ["briefing"]
    event.save()

    data = panel(client, tournament, event, role, schedule_viewer_for)

    expected = "briefing" if role == "soccer.committee" else "interview"
    assert data["categories"][0]["category"] == expected
