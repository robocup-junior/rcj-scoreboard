"""PostgreSQL: saving a blocked-period event and auto-place both take the tournament lock (#388 B3).

The main thread holds the tournament row lock, as a block save does. Auto-place, in a second
thread, must wait behind it and then see the block: it runs wholly before the save or wholly
after it, never against a half state. Synced on ``pg_locks``, not on sleeps.
"""

import datetime

import pytest
from django.db import connection
from django.urls import reverse

from core.models import TeamEvent
from core.tests.factories import make_event_block
from core.tests.test_archive_under_lock_pg import race
from soccer.models import Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.scheduling_helpers import at, open_field, pending_match
from tests.helpers import as_add_events

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def test_auto_place_waits_for_a_block_being_saved_and_then_honours_it(tournament, league, stage):
    open_field(tournament)
    match = pending_match(stage, duration=None)

    def save_the_block():
        make_event_block(
            tournament=tournament,
            name="Ceremony",
            date=tournament.start_date,
            starts_at=datetime.time(9),
            ends_at=datetime.time(9, 45),
            kind="blocked",
            grid_after="restart",
        )

    race(
        tournament,
        lambda: autoplace_stage(stage, n_referees_per_match=0),
        archive=False,
        while_blocked=save_the_block,
    )
    match = Match.objects.get(pk=match.pk)
    assert match.scheduled_start == at(tournament, 9, 45)


def test_event_save_refuses_an_archive_that_commits_while_it_waits(host_client, tournament):
    url = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Photo",
        "starts_at": f"{tournament.start_date.isoformat()}T11:00",
        "ends_at": f"{tournament.start_date.isoformat()}T11:15",
        "kind": "blocked",
        "grid_after": "restart",
    }
    response = race(tournament, lambda: host_client.post(url, as_add_events(payload)))
    assert response.status_code == 423
    assert not TeamEvent.objects.exists()
