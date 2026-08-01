"""View-layer tests for the Rescue Simulation judge scoring page
(rescue/judging_simulation.py). Scoring-formula correctness (score floor
at -1000, clock cap at the map's duration_seconds) is covered separately
in rescue/tests/test_judging.py (pure-function, no DB); these tests only
exercise the view's HTTP contract.

Simulation has no shared RUN_STAGE_TYPES wiring (see
judging_simulation.py's module docstring) -- stages/maps/runs are built
directly via factories rather than the Line/Maze-only `_run_stage`
helper.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TournamentFactory, UserFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRunFactory
from rescue.tests.test_views import _member, _rescue_league

pytestmark = pytest.mark.django_db


def _simulation_stage(tournament=None):
    tournament = tournament or TournamentFactory()
    league = _rescue_league(tournament)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )


def _simulation_run(stage, **overrides):
    map_ = RescueMapFactory(stage=stage, duration_seconds=480)
    field = RescueFieldFactory(tournament=stage.league.tournament)
    return RescueRunFactory(stage=stage, map=map_, field=field, **overrides)


def _judge_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_judge_simulation",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def test_judge_simulation_get_renders_for_editor(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"Finish" in resp.content


def test_judge_simulation_get_rejected_for_unaffiliated_user(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage)
    client.force_login(UserFactory())

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code in (403, 404)


def test_judge_simulation_post_computes_and_persists_score(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 340, "minutes": 7, "seconds": 23},
    )
    assert resp.status_code in (302, 303)

    run.refresh_from_db()
    assert run.score == 340
    assert run.raw_score == 340
    assert run.time_seconds == 7 * 60 + 23
    assert run.status == RescueRun.Status.SCORED
    assert run.judge_log["manual_entry"] is True


def test_judge_simulation_post_clamps_score_floor(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": -1500, "minutes": 3, "seconds": 0},
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.score == -1000


def test_judge_simulation_post_clamps_time_to_map_duration(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)  # map.duration_seconds=480
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 50, "minutes": 20, "seconds": 0},  # 1200s, well past 480s cap
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.time_seconds == 480


def test_judge_simulation_post_rejected_for_unaffiliated_user(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(UserFactory())

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 10, "minutes": 0, "seconds": 0},
    )
    assert resp.status_code in (403, 404)
    run.refresh_from_db()
    assert run.score == 0


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED])
def test_judge_simulation_post_rejected_when_locked(client, locked_status):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=locked_status, score=42, raw_score=42)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 999, "minutes": 0, "seconds": 0},
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.score == 42


def test_judge_simulation_get_rejected_for_non_simulation_stage(client):
    """_require_simulation_stage must 404 on a Line-typed stage."""
    from rescue.tests.test_views import _run_stage

    tournament = TournamentFactory(is_public=False)
    line_stage = _run_stage(tournament)
    run = RescueRunFactory(stage=line_stage)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, line_stage.league, line_stage, run))
    assert resp.status_code == 404


def test_judge_simulation_get_resumes_prior_manual_entry(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(
        stage,
        status=RescueRun.Status.SCORED,
        score=88,
        judge_log={"manual_entry": True, "score": 88, "minutes": 2, "seconds": 5},
    )
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"88" in resp.content
