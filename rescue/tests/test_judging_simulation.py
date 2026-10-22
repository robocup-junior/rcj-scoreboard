"""View-layer tests for the Rescue Simulation judge scoring page
(rescue/judging_simulation.py). Scoring-formula correctness (score floor
at -1000, fixed 600s clock cap) is covered separately in
rescue/tests/test_judging.py (pure-function, no DB); these tests only
exercise the view's HTTP contract.

Simulation has no shared RUN_STAGE_TYPES wiring (see
judging_simulation.py's module docstring) -- stages/maps/runs are built
directly via factories rather than the Line/Maze-only `_run_stage`
helper.
"""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TournamentFactory, UserFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.test_views import _member, _rescue_league, _staff

pytestmark = pytest.mark.django_db


def _simulation_stage(tournament=None):
    tournament = tournament or TournamentFactory()
    league = _rescue_league(tournament)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )


def _simulation_run(stage, **overrides):
    """Simulation runs never carry a map (MAP_STAGE_TYPES is Line/Maze only)."""
    field = RescueFieldFactory(tournament=stage.league.tournament)
    return RescueRunFactory(stage=stage, map=None, field=field, **overrides)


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


def test_judge_simulation_get_renders_for_committee(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_staff(tournament, "rescue.committee"))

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


def test_judge_simulation_post_rejects_time_over_600_seconds(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 50, "minutes": 70, "seconds": 0},  # a "70" typo, well past 10:00
    )
    assert resp.status_code == 400
    assert b"cannot exceed 10:00" in resp.content
    run.refresh_from_db()
    assert run.time_seconds == 0
    assert run.status == RescueRun.Status.PENDING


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


def test_judge_simulation_post_refused_when_run_was_signed_after_page_load(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.RUNNING)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _judge_url(tournament, stage.league, stage, run)
    assert client.get(url).context["locked"] is False

    signed = RescueRun.objects.get(pk=run.pk)
    signed.status = RescueRun.Status.SIGNED
    signed.score = signed.raw_score = 42
    signed.save()

    resp = client.post(url, {"score": 999, "minutes": 1, "seconds": 0})

    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors and errors[0].startswith("This run is Signed and can no longer be judged")
    run.refresh_from_db()
    assert (run.status, run.score, run.time_seconds) == (RescueRun.Status.SIGNED, 42, 0)


def test_judge_simulation_get_rejected_for_non_simulation_stage(client):
    """The simulation judge view must 404 on a Line-typed stage."""
    from rescue.tests.test_views import _run_stage, _staff

    tournament = TournamentFactory(is_public=False)
    line_stage = _run_stage(tournament)
    run = RescueRunFactory(stage=line_stage)
    client.force_login(_staff(tournament, "rescue.committee"))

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
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"88" in resp.content
