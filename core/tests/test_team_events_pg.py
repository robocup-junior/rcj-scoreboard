"""PostgreSQL: a team event save takes the tournament lock like auto-place does (#435).

The main thread holds the tournament row lock; the writer in a second thread must wait
behind it, then refuse an archive that committed meanwhile. Synced on ``pg_locks``.
"""

import pytest
from django.db import connection
from django.urls import reverse

from core.models import TeamEvent
from core.tests.factories import TeamFactory
from core.tests.test_archive_under_lock_pg import race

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
        "starts_at": f"{day}T10:00",
        "ends_at": f"{day}T10:15",
        "place": "Room B",
        "teams": [team.pk],
        "visibility": "internal",
    }
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    assert not TeamEvent.objects.exists()


def test_publish_and_series_refuse_a_late_archive(host_client, tournament, league):
    team = TeamFactory(league=league)
    day = tournament.start_date.isoformat()
    url = reverse("tournament:team_event_series", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Interview",
        "kind": "interview",
        "start": f"{day}T10:00",
        "slot_minutes": 15,
        "gap_minutes": 0,
        "teams": [team.pk],
        "create": "1",
    }
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    assert not TeamEvent.objects.exists()
