"""Two passes racing for the same outbox on PostgreSQL send each row once (skip_locked)."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core import mail
from django.db import connection, connections
from django.test import override_settings

from core.models import NotificationDelivery, NotificationSettings
from core.notifications import outbox
from core.tests.factories import TournamentFactory

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="needs SELECT ... SKIP LOCKED"),
]


def test_parallel_drains_send_each_delivery_once():
    with override_settings(PUBLIC_BASE_URL="https://x.example.test", NOTIFY_SEND_PER_MINUTE=100):
        tournament = TournamentFactory()
        NotificationSettings.objects.create(tournament=tournament, enabled=True)
        for i in range(12):
            NotificationDelivery.objects.create(
                tournament=tournament,
                email=f"p{i}@example.test",
                kind="reminder",
                subject="s",
                payload={"heading": "s"},
            )
        barrier = threading.Barrier(2)

        def run():
            try:
                barrier.wait()
                return outbox.drain().sent
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            sent = sum(pool.map(lambda _: run(), range(2)))
        assert sent == 12
        assert len(mail.outbox) == 12
        assert NotificationDelivery.objects.filter(status="sent").count() == 12
