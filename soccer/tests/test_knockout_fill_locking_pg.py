"""PostgreSQL: filling planned rows (knockout or Swiss) while auto-place runs on the stage (#378).

Both take the tournament lock first, so one waits for the other and nothing deadlocks.
"""

import datetime
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from django.db import connection, transaction

from core.models import StageRound
from soccer.fixtures import edits
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.sweep,
]


def _short_lock_timeout():
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")


@pytest.mark.parametrize("swiss", [False, True], ids=["knockout", "swiss"])
def test_knockout_fill_and_autoplace_on_one_stage_wait_for_each_other_without_deadlock(swiss):
    if swiss:
        stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    else:
        stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=6, se_bracket_size=8)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    if swiss:
        generate_fixtures(stage)
    else:
        plan_single_elim(stage)
    autoplace_stage(stage)
    if swiss:
        _play(StageRound.objects.get(stage=stage, index=1))
    fill_holds_lock = threading.Event()
    order = []
    real_write = edits.write_matches

    def slow_write(*args, **kwargs):
        # The fill holds the tournament lock here; give auto-place time
        # to start and block on the tournament row before the fill commits.
        fill_holds_lock.set()
        time.sleep(1)
        return real_write(*args, **kwargs)

    def filling():
        try:
            _short_lock_timeout()
            with mock.patch.object(edits, "write_matches", slow_write):
                generate_fixtures(stage)
            order.append("fill")
        finally:
            connection.close()

    def placing():
        try:
            assert fill_holds_lock.wait(timeout=10)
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
    if swiss:
        assert StageRound.objects.get(stage=stage, index=2).paired_at is not None
        assert not Match.objects.filter(stage=stage, stage_round__index=2, home_team=None).exists()
    else:
        assert Match.objects.filter(stage=stage, home_team__isnull=False).count() == 4
