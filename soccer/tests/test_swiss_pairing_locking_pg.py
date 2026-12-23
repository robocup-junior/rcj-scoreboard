"""PostgreSQL: Swiss pairing fills planned rows while auto-place runs on the same stage (#378).

Pairing locks tournament > stage > round > matches; auto-place locks tournament > matches.
Both start at the tournament row, so one waits for the other and nothing deadlocks.
"""

import datetime
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from django.db import connection, transaction

from core.models import StageRound
from soccer.fixtures import generate_swiss_round, proposal
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
    pytest.mark.sweep,
]


def _short_lock_timeout():
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")


def test_pairing_and_autoplace_on_one_stage_wait_for_each_other_without_deadlock():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    generate_swiss_round(stage)
    autoplace_stage(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    pairing_holds_locks = threading.Event()
    order = []
    real_fill = proposal.write_matches

    def slow_fill(*args, **kwargs):
        # Pairing holds the tournament, stage and round locks here; give auto-place time
        # to start and block on the tournament row before pairing commits.
        pairing_holds_locks.set()
        time.sleep(1)
        return real_fill(*args, **kwargs)

    def pairing():
        try:
            _short_lock_timeout()
            with mock.patch.object(proposal, "write_matches", slow_fill):
                generate_swiss_round(stage)
            order.append("pairing")
        finally:
            connection.close()

    def placing():
        try:
            assert pairing_holds_locks.wait(timeout=10)
            _short_lock_timeout()
            with transaction.atomic():
                autoplace_stage(stage)
            order.append("autoplace")
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(pairing), pool.submit(placing)]
        for future in futures:
            future.result(timeout=30)

    assert order == ["pairing", "autoplace"]
    assert StageRound.objects.get(stage=stage, index=2).paired_at is not None
    assert not Match.objects.filter(stage=stage, stage_round__index=2, home_team=None).exists()
