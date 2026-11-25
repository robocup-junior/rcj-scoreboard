"""Clearing event fields releases the previous reservation."""

import datetime
import json

import pytest
from django.urls import reverse

from core import audience
from core.team_events.service import (
    save_team_event,
)
from core.tests.factories import FieldFactory, TeamFactory

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def test_clearing_fields_overrides_stale_proposed_item(host_client, tournament, league):
    field = FieldFactory(tournament=tournament)
    team = TeamFactory(league=league)
    data = {
        "name": "Interview",
        "kind": "interview",
        "place": "Room B",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 20),
        "fields": [field],
        "audience": audience.from_values([f"t:{team.pk}"], tournament),
    }
    event = save_team_event(tournament, data, confirm=True)
    response = host_client.post(
        reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk}),
        {
            "name": event.name,
            "kind": event.kind,
            "place": event.place,
            "scheduling": event.scheduling,
            "audience": [f"t:{team.pk}"],
            "tables": [],
            "items_json": json.dumps(
                [
                    {
                        "start": data["starts_at"].isoformat(),
                        "end": data["ends_at"].isoformat(),
                        "tables": [field.pk],
                    }
                ]
            ),
        },
    )
    assert response.status_code == 302
    assert not event.fields.exists()
