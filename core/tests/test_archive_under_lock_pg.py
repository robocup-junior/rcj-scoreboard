"""PostgreSQL races between the archive toggle and writers that lock the tournament (#213).

The main thread plays ``TournamentArchiveView``: it locks the tournament row and archives
it. The writer runs in a second thread; its dispatch check still reads the live row. Once
``pg_locks`` shows the writer waiting, the archive commits, and the writer must refuse.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction
from django.urls import reverse

from core.models import Tournament

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def _wait_until_blocked(pid, timeout=10):
    deadline = time.monotonic() + timeout
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = %s AND NOT granted", [pid])
            if cursor.fetchone()[0]:
                return
            time.sleep(0.02)
    raise AssertionError("the writer never waited on a lock")


def race(tournament, write, *, archive=True, while_blocked=None):
    """Run ``write`` in a thread while this thread holds the tournament row lock.

    With ``archive``, the locked row is archived the way ``TournamentArchiveView`` does
    it. ``while_blocked`` runs once the writer waits on a lock, before the lock is
    released. Returns what ``write`` returned.
    """
    started = threading.Event()
    pid = {}

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid["writer"] = cursor.fetchone()[0]
            started.set()
            return write()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
            if archive:
                locked.is_archived = True
                locked.save(update_fields=["is_archived", "updated_at"])
            future = pool.submit(run)
            assert started.wait(timeout=5)
            _wait_until_blocked(pid["writer"])
            if while_blocked is not None:
                while_blocked()
        return future.result(timeout=10)


def test_tournament_edit_refuses_an_archive_that_commits_while_it_waits(host_client, tournament):
    url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Renamed",
        "slug": tournament.slug,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "description": tournament.description,
    }
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert tournament.name != "Renamed"
