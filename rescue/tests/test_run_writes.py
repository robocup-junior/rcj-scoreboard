"""Real row-lock ordering of Rescue run writes (judge POSTs and the edit form).

SQLite ignores ``select_for_update``, so these only run on PostgreSQL (CI).
The single-connection stale/locked behaviour is covered in ``test_views.py``
and the ``test_judging_*`` modules.
"""

import threading

import pytest
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TournamentFactory
from rescue import run_writes
from rescue import views as rescue_views
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.test_views import _member, _rescue_league, _run_stage, _staff

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != "postgresql", reason="SQLite ignores select_for_update."
    ),
]


def _thread(results, fn):
    def run():
        try:
            results.append(fn())
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def _signal_lock_entered(monkeypatch):
    """Event set when a view starts taking the run row lock."""
    entered, real = threading.Event(), run_writes.lock_run

    def wrapper(*args, **kwargs):
        entered.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(run_writes, "lock_run", wrapper)
    monkeypatch.setattr(rescue_views, "lock_run", wrapper)
    return entered


def _url(name, tournament, stage, run):
    return reverse(
        f"rescue:{name}",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def test_judge_screen_post_waits_for_an_uncommitted_sign_off_and_is_refused(monkeypatch):
    tournament = TournamentFactory(is_public=False)
    stage = StageFactory(
        league=_rescue_league(tournament),
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_SIMULATION,
    )
    run = RescueRunFactory(
        stage=stage,
        map=None,
        field=RescueFieldFactory(tournament=tournament),
        status=RescueRun.Status.SCORED,
        score=42,
    )
    judge = Client()
    judge.force_login(_staff(tournament, "rescue.committee"))
    url = _url("stage_run_judge_simulation", tournament, stage, run)
    entered = _signal_lock_entered(monkeypatch)
    results = []

    with transaction.atomic():
        # A sign-off in progress: it holds the row until it commits.
        signing = RescueRun.objects.select_for_update().get(pk=run.pk)
        signing.status = RescueRun.Status.SIGNED
        signing.save()
        thread = _thread(
            results, lambda: judge.post(url, {"score": 999, "minutes": 0, "seconds": 0})
        )
        assert entered.wait(timeout=30)
        thread.join(timeout=1)
        assert thread.is_alive()
    thread.join(timeout=10)

    assert [resp.status_code for resp in results] == [302]
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SIGNED, 42)


@pytest.mark.parametrize("action", ["save", "reset"])
def test_host_edit_waits_for_an_in_flight_judge_save_and_is_refused_as_stale(monkeypatch, action):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.READY)
    host = Client()
    host.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _url("stage_run_edit", tournament, stage, run)
    version = host.get(url).context["run_version"]
    data = {
        "field": run.field_id,
        "map": run.map_id,
        "status": RescueRun.Status.READY,
        "score": 0,
        "time_seconds": 0,
        "adjustment": 0,
        "version": version,
        "action": action,
    }
    entered = _signal_lock_entered(monkeypatch)
    results = []

    with transaction.atomic():
        # A judge save in progress, holding the row until it commits.
        judged = RescueRun.objects.select_for_update().get(pk=run.pk)
        judged.status = RescueRun.Status.SCORED
        judged.score = 120
        judged.save()
        thread = _thread(results, lambda: host.post(url, data))
        assert entered.wait(timeout=30)
        thread.join(timeout=1)
        assert thread.is_alive()
    thread.join(timeout=10)

    assert [resp.status_code for resp in results] == [409]
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)


def test_judge_waits_for_map_draft_change_and_refuses_to_score(monkeypatch):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.READY)
    judge = Client()
    judge.force_login(_staff(tournament, "rescue.committee"))
    target = _url("stage_run_judge_line", tournament, stage, run)
    entered = _signal_lock_entered(monkeypatch)
    results = []
    with transaction.atomic():
        map_ = type(run.map).objects.select_for_update().get(pk=run.map_id)
        map_.is_finished = False
        map_.save()
        worker = _thread(
            results,
            lambda: judge.post(
                target,
                {
                    "judge_log_json": "{}",
                    "time_seconds": "00:30",
                },
            ),
        )
        assert entered.wait(timeout=30)
        worker.join(timeout=1)
        assert worker.is_alive()
    worker.join(timeout=10)
    assert [response.status_code for response in results] == [302]
    run.refresh_from_db()
    assert (run.status, run.score, run.time_seconds, run.judge_log) == (
        RescueRun.Status.READY,
        0,
        0,
        {},
    )
