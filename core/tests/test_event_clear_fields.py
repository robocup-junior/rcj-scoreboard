"""Clearing event fields releases the previous reservation."""

import json

import pytest

from core.audience import Audience, Directory
from core.team_events.writes import save_team_event
from core.tests.factories import FieldFactory, TeamFactory
from tests.helpers import at, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_clearing_fields_overrides_stale_proposed_item(host_client, tournament, league):
    field = FieldFactory(tournament=tournament)
    team = TeamFactory(league=league)
    data = {
        "name": "Interview",
        "kind": "interview",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 20),
        "fields": [field],
        "audience": Audience.from_values([f"t:{team.pk}"], Directory(tournament)),
    }
    event = save_team_event(tournament, data, confirm=True)
    response = host_client.post(
        url("team_event_edit", event),
        {
            "name": event.name,
            "categories": [event.kind],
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
