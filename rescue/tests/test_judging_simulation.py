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
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueRunFactory
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.views_helpers import (
    _member,
    _simulation_run,
    _simulation_stage,
    _staff,
)

pytestmark = pytest.mark.django_db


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


def test_the_judge_page_gets_the_score_and_time_limits_of_the_rule_set(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    rules = rule_set_for(stage)
    for node in rules.definition["nodes"]:
        if node.get("binds") == "sim.score":
            node["settings"].update(min=-7, max=111)
        if node.get("binds") == "sim.time":
            node["settings"]["limit"] = 333
    rules.save()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    ctx = client.get(_judge_url(tournament, stage.league, stage, run)).context
    assert (ctx["min_score"], ctx["max_score"], ctx["max_time_seconds"]) == (-7, 111, 333)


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


def test_judge_simulation_post_clamps_time_to_600_seconds(client):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"score": 50, "minutes": 70, "seconds": 0},  # a "70" typo, well past 10:00
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.time_seconds == 600


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW])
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
    assert errors == ["This run is locked and can no longer be judged."]
    run.refresh_from_db()
    assert (run.status, run.score, run.time_seconds) == (RescueRun.Status.SIGNED, 42, 0)


def test_judge_simulation_get_rejected_for_non_simulation_stage(client):
    """The simulation judge view must 404 on a Line-typed stage."""
    from rescue.tests.views_helpers import _run_stage, _staff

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


def test_stale_judge_retains_the_draft_after_another_judge_scores(client, tournament):
    stage = _simulation_stage(tournament)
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
