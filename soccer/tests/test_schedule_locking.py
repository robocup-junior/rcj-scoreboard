"""PostgreSQL regression for schedule locks beside fixture-generation locks."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction

from core.models import Stage, Tournament
from soccer.fixtures.common import lock_stage
from soccer.models import STAGE_TYPE_SINGLE_ELIM
from soccer.scheduling import autoplace_stage
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.scheduling_helpers import pending_match

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def test_autoplace_does_not_deadlock_with_stage_first_fixture_generation(stage):
    stage.stage_type = STAGE_TYPE_SINGLE_ELIM
    stage.save()
    SoccerStageConfigFactory(stage=stage)
    # A real row also catches accidental ancestor locks from the joined Match
    # filter, even if the explicit Stage lock is removed.
    pending_match(stage)
    tournament_id = stage.league.tournament_id
    fixture_has_stage = threading.Event()
    scheduler_has_tournament = threading.Event()

    def fixture_generation():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '3s'")
                # Single-elimination generation locks the joined stage/league/
                # tournament rows. Pause after its first row lock to exercise
                # the inverse order without depending on query-plan timing.
                Stage.objects.select_for_update(of=("self",)).get(pk=stage.pk)
                fixture_has_stage.set()
                assert scheduler_has_tournament.wait(timeout=5)
                lock_stage(
                    stage,
                    STAGE_TYPE_SINGLE_ELIM,
                    lock_parents=("league", "league__tournament"),
                )
            return "fixtures finished"
        finally:
            connection.close()

    def scheduling():
        try:
            assert fixture_has_stage.wait(timeout=5)
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '3s'")
                Tournament.objects.select_for_update().get(pk=tournament_id)
                scheduler_has_tournament.set()
                report = autoplace_stage(stage, n_referees_per_match=0)
            assert report.placed_count == 0
            return "schedule finished"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        fixtures = pool.submit(fixture_generation)
        schedule = pool.submit(scheduling)
        assert schedule.result(timeout=10) == "schedule finished"
        assert fixtures.result(timeout=10) == "fixtures finished"
