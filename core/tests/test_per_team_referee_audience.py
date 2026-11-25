"""Per-team events do not add new contact kinds to referee-only audiences."""

import json

import pytest
from django.urls import reverse

from core import audience
from core.models import TeamEvent
from core.team_events.notify import team_event_items
from core.team_events.service import publish_events
from core.teams import contact_kinds
from core.tests.factories import TeamFactory

pytestmark = pytest.mark.django_db


def test_referee_only_audience_does_not_add_custom_contacts(host_client, tournament, league):
    contact_kinds.add_kind(tournament, "Coach")
    team = TeamFactory(league=league)
    team.contacts.create(kind="member", name="Member", email="member@example.test")
    team.contacts.create(kind="coach", name="Coach", email="coach@example.test")
    day = tournament.start_date.isoformat()
    response = host_client.post(
        reverse("tournament:team_event_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Referee briefing",
            "kind": "interview",
            "place": "Interview room",
            "when": "per_team",
            "length": 10,
            "audience": ["s:referees:soccer"],
            "items_json": json.dumps(
                [
                    {
                        "start": f"{day}T10:00",
                        "end": f"{day}T10:10",
                        "tables": [],
                        "team": team.pk,
                        "place": "Interview room",
                    }
                ]
            ),
        },
    )
    assert response.status_code == 302
    event = TeamEvent.objects.get(name__startswith="Referee briefing")
    reached = audience.resolve(tournament, event.audience)
    assert reached.contacts["member"] == {(team.pk, "member@example.test")}
    assert not reached.contacts["coach"]
    publish_events(tournament, [event])
    scopes = {item.scope for item in team_event_items(tournament)}
    assert ("team_coach", team.pk) not in scopes
    assert ("team", team.pk) not in scopes
