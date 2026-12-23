"""PostgreSQL: filling a planned knockout bracket while auto-place runs on the same stage (#378).

The fill locks tournament > stage > the stage's matches by pk; auto-place locks tournament >
matches. Both start at the tournament row, so one waits for the other and nothing deadlocks.
"""

import datetime
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from django.db import connection, transaction

from soccer.fixtures import proposal
from soccer.fixtures.single_elim import generate_single_elim, plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
    pytest.mark.sweep,
]


def _short_lock_timeout():
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")


def test_knockout_fill_and_autoplace_on_one_stage_wait_for_each_other_without_deadlock():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=6, se_bracket_size=8)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    plan_single_elim(stage)
    autoplace_stage(stage)
    fill_holds_locks = threading.Event()
    order = []
    real_write = proposal.write_matches

    def slow_write(*args, **kwargs):
        # The fill holds the tournament, stage and match locks here; give auto-place time
        # to start and block on the tournament row before the fill commits.
        fill_holds_locks.set()
        time.sleep(1)
        return real_write(*args, **kwargs)

    def filling():
        try:
            _short_lock_timeout()
            with mock.patch.object(proposal, "write_matches", slow_write):
                generate_single_elim(stage)
            order.append("fill")
        finally:
            connection.close()

    def placing():
        try:
            assert fill_holds_locks.wait(timeout=10)
            _short_lock_timeout()
            with transaction.atomic():
                autoplace_stage(stage)
            order.append("autoplace")
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(filling), pool.submit(placing)]
        for future in futures:
            future.result(timeout=30)

    assert order == ["fill", "autoplace"]
    assert Match.objects.filter(stage=stage, home_team__isnull=False).count() == 4
