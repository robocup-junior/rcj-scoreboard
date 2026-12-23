"""Two passes racing for the same outbox on PostgreSQL send each row once (skip_locked)."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core import mail
from django.db import connection, connections
from django.test import override_settings
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin, outbox
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="needs SELECT ... SKIP LOCKED"),
    pytest.mark.sweep,
]


@pytest.mark.sweep
def test_parallel_drains_send_each_delivery_once():
    with override_settings(PUBLIC_BASE_URL="https://x.example.test", NOTIFY_SEND_PER_MINUTE=100):
        tournament = TournamentFactory()
        NotificationSettings.objects.create(tournament=tournament, enabled=True)
        team = TeamFactory(league=LeagueFactory(tournament=tournament))
        for i in range(12):
            # Each delivery has both active consent and a current audience role.
            team.contacts.create(email=f"p{i}@example.test", kind="mentor")
            optin.record_optin(tournament, f"p{i}@example.test", source="host")
            OutboundEmail.objects.create(
                tournament=tournament,
                to_email=f"p{i}@example.test",
                kind="reminder",
                subject="s",
                send_after=timezone.now(),
                payload={"heading": "s", "lines": ["Match reminder"]},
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
        assert OutboundEmail.objects.filter(status="sent").count() == 12


def test_two_planners_racing_queue_one_reminder():
    import datetime as dt

    from core.notifications import optin as optins
    from core.notifications.planner import plan_tournament
    from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
    from soccer.tests.factories import MatchFactory

    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    team.contacts.create(email="c@example.test", kind="mentor")
    optins.record_optin(tournament, "c@example.test", source="host")
    MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=team,
        away_team=TeamFactory(league=league),
        scheduled_start=dt.datetime(2030, 3, 14, 14, tzinfo=dt.UTC),
    )
    plan_tournament(tournament, dt.datetime(2030, 3, 14, 8, tzinfo=dt.UTC))
    barrier = threading.Barrier(2)

    def run(_):
        try:
            barrier.wait()
            # 13:46: the seeded match reminder 15 minutes before 14:00 is due (ReminderRule).
            return plan_tournament(tournament, dt.datetime(2030, 3, 14, 13, 46, tzinfo=dt.UTC))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, range(2)))
    assert OutboundEmail.objects.filter(kind="reminder").count() == 1
