"""Helpers shared between tests, moved out of ``test_item_people``."""

import json

from core.tests.factories import PersonFactory, RoleAssignmentFactory, RoleFactory, UserFactory
from tests.helpers import url


def _volunteer(tournament, first, last, role_name=None, **kwargs):
    volunteer = PersonFactory(
        tournament=tournament, first_name=first, last_name=last, user=UserFactory(), **kwargs
    )
    if role_name:
        role = RoleFactory(tournament=tournament, name=role_name)
        RoleAssignmentFactory(person=volunteer, role=role)
    return volunteer


def _add(client, tournament, people, key="presentation", **extra):
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T10:00", "end": f"{day}T10:30", "tables": []}
    return client.post(
        url("team_event_create", tournament),
        {
            "name": "Talk",
            "categories": [key],
            "when": "once",
            "length": 30,
            "audience": ["everyone"],
            "items_json": json.dumps([item]),
            "people_present": "1",
            "person": [f"{role}|{person}" for role, person in people if person],
            **extra,
        },
    )
