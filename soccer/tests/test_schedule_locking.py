"""PostgreSQL regression for schedule locks beside fixture-generation locks."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction

from core.models import Stage, Tournament
from soccer.fixtures.common import lock_stage
from soccer.models import STAGE_TYPE_SINGLE_ELIM
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.scheduling_helpers import pending_match

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


@pytest.mark.sweep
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


def test_a_ripple_apply_races_assign_referee_and_autoplace_without_deadlock(stage):
    import datetime

    from soccer.referees.assignments import assign_referee
    from soccer.schedule import ripple
    from soccer.schedule.changes import ScheduleChange, change_schedule
    from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match

    tournament = stage.league.tournament
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    first = scheduled_match(stage, sequence=1, start=at(tournament, 9), field=field)
    second = scheduled_match(stage, sequence=2, start=at(tournament, 9, 25), field=field)
    waiting = pending_match(stage, sequence=3)
    ref = eligible_referee(stage.league)
    result = ripple.preview(stage, {first.pk: first.version}, 25)
    assert result.collisions  # first runs into second: applied with the collision flagged

    def timed(work):
        def run():
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    return work()
            finally:
                connection.close()

        return run

    def apply_ripple():
        change_schedule(
            [ScheduleChange(first, first.version, at(tournament, 9, 25), field)],
            accepted_problems={(c.match.pk, c.kind) for c in result.collisions},
            expected_versions={second.pk: second.version},
        )
        return "ripple"

    def assign():
        assign_referee(second, ref)
        return "assign"

    def place():
        autoplace_stage(stage, n_referees_per_match=0)
        return "place"

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(timed(job)) for job in (apply_ripple, assign, place)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result(timeout=20))
            except Exception as exc:  # a stale refusal is fine; a deadlock or timeout is not
                assert "changed" in str(exc) or "stale" in str(exc).lower(), exc
                outcomes.append("refused")
    assert len(outcomes) == 3 and waiting.pk
