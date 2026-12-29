"""View-layer tests for the Rescue Simulation judge scoring page
(rescue/judging_simulation.py). These tests only exercise the view's HTTP contract.

Simulation has no shared RUN_STAGE_TYPES wiring (see
judging_simulation.py's module docstring) -- stages/maps/runs are built
directly via factories rather than the Line/Maze-only `_run_stage`
helper.
"""

import pytest
from django.contrib.messages import get_messages

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.views_helpers import (
    _member,
    _simulation_run,
    _simulation_stage,
    _staff,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a stage, built once for the module."""
    tournament = TournamentFactory(is_public=False)
    return tournament, _simulation_stage(tournament)


world = module_world(build_world)


def test_judge_simulation_post_refused_when_run_was_signed_after_page_load(client, world):
    tournament, stage = world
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
    assert errors == ["This run is locked and can no longer be judged."]
    run.refresh_from_db()
    assert (run.status, run.score, run.time_seconds) == (RescueRun.Status.SIGNED, 42, 0)


def test_judge_simulation_get_resumes_prior_manual_entry(client, world):
    tournament, stage = world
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


def test_stale_judge_retains_the_draft_after_another_judge_scores(client, world):
    tournament, stage = world
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _judge_url(tournament, stage.league, stage, run)
    data = {"score": 340, "minutes": 7, "seconds": 23, "version": run.version}
    assert client.post(url, data).status_code == 302
    response = client.post(url, data | {"score": 300})
    assert response.status_code == 409
    assert response.context["draft"]["Score"] == "300"
    run.refresh_from_db()
    assert run.score == 340
