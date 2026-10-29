"""PostgreSQL: a sync takes the tournament lock like every other schedule writer (#411).

The main thread holds the tournament row lock, as a block edit or an auto-place does. The
sync, in a second thread, must wait behind it, and an archive that commits meanwhile makes it
hold instead of writing. Synced on ``pg_locks``, not on sleeps.
"""

import datetime

import pytest
from django.db import connection

from core.ical import sync
from core.ical_models import CalendarFeed
from core.models import EventBlock
from core.tests.test_archive_under_lock_pg import race
from core.tests.test_ical_sync import SECRET, Fake, ics, one

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def make_feed(tournament):
    return CalendarFeed.objects.create(
        tournament=tournament, name="Venue", url=SECRET, default_kind="blocked"
    )


def test_a_sync_waits_for_a_block_edit_and_then_sees_it(tournament):
    feed = make_feed(tournament)
    body = ics(one(tournament, summary="Photo"))

    def edit_a_block_meanwhile():
        EventBlock.objects.create(
            tournament=tournament,
            name="Hand made",
            date=tournament.start_date,
            starts_at=datetime.time(8),
            ends_at=datetime.time(9),
            kind="info",
        )

    run = race(
        tournament,
        lambda: sync.sync_feed(feed.pk, trigger="scheduled", fetcher=Fake(body)),
        archive=False,
        while_blocked=edit_a_block_meanwhile,
    )
    assert run.status == "ok"
    assert set(EventBlock.objects.values_list("name", flat=True)) == {"Hand made", "Photo"}


def test_a_sync_refuses_an_archive_that_commits_while_it_waits(tournament):
    feed = make_feed(tournament)
    run = race(
        tournament,
        lambda: sync.sync_feed(feed.pk, trigger="scheduled", fetcher=Fake(ics(one(tournament)))),
        archive=True,
    )
    assert run.status == "held" and "archived" in run.error
    assert not EventBlock.objects.exists()


def test_two_syncs_of_one_feed_do_not_double_import(tournament):
    feed = make_feed(tournament)
    body = ics(one(tournament))
    second = race(
        tournament,
        lambda: sync.sync_feed(feed.pk, trigger="manual", fetcher=Fake(body)),
        archive=False,
        while_blocked=lambda: None,
    )
    third = sync.sync_feed(feed.pk, trigger="scheduled", fetcher=Fake(body))
    assert second.status == "ok" and third.status == "unchanged"
    assert EventBlock.objects.filter(source=feed).count() == 1
