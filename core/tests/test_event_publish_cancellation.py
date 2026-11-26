"""A published event can publish its later cancellation."""

import datetime

import pytest
from django.urls import reverse

from core import audience
from core.models import TeamEvent
from core.team_events.service import (
    publish_events,
    save_team_event,
    set_cancelled,
)
from core.tests.factories import TeamFactory
from tests.helpers import publish_items

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def test_published_cancellation_can_be_published_through_page(host_client, tournament, league):
    team = TeamFactory(league=league)
    event = save_team_event(
        tournament,
        {
            "name": "Interview",
            "kind": "interview",
            "new_room": "Room B",
            "starts_at": at(tournament, 10),
            "ends_at": at(tournament, 10, 20),
            "audience": audience.from_values([f"t:{team.pk}"], tournament),
        },
        confirm=True,
    )
    publish_events(tournament, [event])
    event.refresh_from_db()
    set_cancelled(tournament, event, cancelled=True)
    url = reverse("tournament:team_event_publish", kwargs={"slug": tournament.slug})
    page = host_client.get(url, {"event": event.pk})
    assert page.status_code == 302 and f"publish=event:{event.pk}" in page["Location"]
    assert publish_items(host_client, tournament, [("event", event.pk)]).status_code == 200
    event.refresh_from_db()
    assert event.published_snapshot["status"] == TeamEvent.Status.CANCELLED
