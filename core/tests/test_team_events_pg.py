"""PostgreSQL: a team event save takes the tournament lock like auto-place does (#435).

The main thread holds the tournament row lock; the writer in a second thread must wait
behind it, then refuse an archive that committed meanwhile. Synced on ``pg_locks``.
"""

import json

import pytest
from django.db import connection
from django.urls import reverse

from core.models import TeamEvent
from core.tests.factories import TeamFactory
from core.tests.test_archive_under_lock_pg import race
from tests.helpers import legacy_audience

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def test_event_save_refuses_an_archive_that_commits_while_it_waits(host_client, tournament, league):
    team = TeamFactory(league=league)
    url = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    day = tournament.start_date.isoformat()
    payload = {
        "name": "Interview",
        "kind": "interview",
        "when": "once",
        "length": 15,
        "place": "Room B",
        "teams": [team.pk],
        "items_json": json.dumps(
            [{"start": f"{day}T10:00", "end": f"{day}T10:15", "tables": [], "place": "Room B"}]
        ),
    }
    payload = legacy_audience(payload)  # the Who tree's POST (P-C20)
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    assert not TeamEvent.objects.exists()


def test_adding_several_events_refuses_a_late_archive(host_client, tournament, league):
    team = TeamFactory(league=league)
    day = tournament.start_date.isoformat()
    url = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Interview",
        "kind": "interview",
        "when": "per_team",
        "length": 15,
        "teams": [team.pk],
        "items_json": json.dumps(
            [
                {
                    "start": f"{day}T10:00",
                    "end": f"{day}T10:15",
                    "tables": [],
                    "place": "Room B",
                    "team": team.pk,
                },
                {
                    "start": f"{day}T10:15",
                    "end": f"{day}T10:30",
                    "tables": [],
                    "place": "Room B",
                    "team": team.pk,
                },
            ]
        ),
    }
    payload = legacy_audience(payload)  # the Who tree's POST (P-C20)
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    assert not TeamEvent.objects.exists()
