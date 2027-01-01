"""The No show run status: the judge's button, the ranking, staff's undo and bulk action, the
Runs list filter."""

import importlib
import json

import pytest
from django.apps import apps
from django.contrib.messages import get_messages

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from inspection.tests.factories import LeagueInspectionFactory
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.models import RescueRun, RunPerson
from rescue.rules.service import time_limit
from rescue.run_writes import has_result, plan_status, set_no_show
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import (
    _judge_url,
    _member,
    _run_stage,
    _staff,
)
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db

NO_SHOW = RescueRun.Status.NO_SHOW


def build_world():
    """A tournament with a Line and a Simulation stage in one league, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    line = _run_stage(tournament)
    stages = {
        RESCUE_STAGE_TYPE_LINE: line,
        RESCUE_STAGE_TYPE_SIMULATION: _run_stage(
            tournament, stage_type=RESCUE_STAGE_TYPE_SIMULATION, league=line.league
        ),
    }
    return (
        tournament,
        stages,
        _member(tournament, TournamentMembership.Role.HOST),
        _staff(tournament, "rescue.committee"),
    )


world = module_world(build_world)


def _run(stage, **run):
    if stage.stage_type == RESCUE_STAGE_TYPE_SIMULATION:
        run.setdefault("map", None)
    return RescueRunFactory(stage=stage, **run)


def test_the_judges_no_show_scores_zero_locks_the_run_and_never_wipes_a_result(client, world):
    """The typed Simulation page takes the judge's no show as a form post (Line and Maze runs use
    ``rescue.judge``'s no-show endpoint)."""
    tournament, stages, host, _committee = world
    stage = stages[RESCUE_STAGE_TYPE_SIMULATION]
    client.force_login(host)
    run = _run(stage, status=RescueRun.Status.PENDING, score=0)
    url = _judge_url(stage, run)
    page = client.get(url).content.decode()
    assert 'name="no_show"' in page and "No show" in page
    assert client.post(url, {"no_show": "1"}).status_code in (302, 303)
    run.refresh_from_db()
    limit = time_limit(stage.pk)
    assert limit and (run.status, run.score, run.raw_score, run.time_seconds) == (
        NO_SHOW,
        0,
        0,
        limit,
    )
    assert run.judge_log == {"no_show": True}
    # Locked like a signed run: a score is refused, the screen offers no button.
    client.post(url, {"judge_log_json": json.dumps({"tiles": {}, "LoPs": 0}), "score": "9"})
    run.refresh_from_db()
    assert (run.status, run.score) == (NO_SHOW, 0)
    assert 'name="no_show"' not in client.get(url).content.decode()

    # The staff paths refuse a wipe; so does the judge's button (a stale screen, a re-opened run).
    for status in (RescueRun.Status.RUNNING, RescueRun.Status.SCORED):
        played = _run(stage, status=status, score=40, raw_score=40, time_seconds=90)
        played.judge_log = {"tiles": {"1": ["checkpoint"]}}
        played.save()
        url = _judge_url(stage, played)
        assert 'name="no_show"' not in client.get(url).content.decode()
        resp = client.post(url, {"no_show": "1"})
        played.refresh_from_db()
        assert (played.status, played.score, played.raw_score, played.time_seconds) == (
            status,
            40,
            40,
            90,
        )
        assert played.judge_log == {"tiles": {"1": ["checkpoint"]}}
        assert "only runs not yet started" in " ".join(
            str(m) for m in get_messages(resp.wsgi_request)
        )

    for locked in (RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW):
        done = _run(stage, status=locked, score=42, raw_score=42)
        client.post(_judge_url(stage, done), {"no_show": "1"})
        done.refresh_from_db()
        assert (done.status, done.score) == (locked, 42)

    # A seated judge who lost the judge role can neither score nor mark a no show.
    run = _run(stage, status=RescueRun.Status.PENDING, score=0)
    url = _judge_url(stage, run)
    judge = UserFactory()
    role = give_permission(judge, tournament, "rescue.judge")
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")
    client.force_login(judge)
    assert client.get(url).status_code == 200  # seated and holding the role
    role.delete()
    assert client.get(url).status_code == 403
    assert client.post(url, {"no_show": "1"}).status_code == 403
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING


def test_the_judges_no_show_follows_the_inspection_gate(client, world):
    _tournament, stages, host, _committee = world
    stage = stages[RESCUE_STAGE_TYPE_SIMULATION]
    run = _run(stage, status=RescueRun.Status.PENDING, score=0)
    LeagueInspectionFactory(
        league=stage.league, mode="every_game", robots_per_team=1, on_missing="block"
    )
    run.team = TeamFactory(league=stage.league)
    run.save()
    client.force_login(host)
    url = _judge_url(stage, run)

    assert 'name="no_show"' not in client.get(url).content.decode()
    resp = client.post(url, {"no_show": "1"})
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert "cannot play" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


@pytest.mark.sweep
def test_a_no_shows_run_time_is_not_a_result_so_it_can_be_moved_back_without_wiping(world):
    stage = world[1][RESCUE_STAGE_TYPE_LINE]
    run = _run(stage, status=RescueRun.Status.PENDING, score=0)
    set_no_show(run, save=False)
    assert run.time_seconds == time_limit(stage.pk) > 0
    assert not has_result(run)
    assert plan_status(run, RescueRun.Status.PENDING) == (None, False)
    assert plan_status(run, RescueRun.Status.SCORED)[0] == "no result to mark as scored"


@pytest.mark.sweep
def test_0009_gives_stored_no_shows_the_run_time_limit_and_back(world):
    migration = importlib.import_module("rescue.migrations.0009_judge_screens")
    stage = world[1][RESCUE_STAGE_TYPE_LINE]
    limit = time_limit(stage.pk)
    old = _run(stage, status=NO_SHOW, score=0, time_seconds=0)
    played = _run(stage, status=RescueRun.Status.SCORED, score=0, time_seconds=0)

    def times():
        return [RescueRun.objects.get(pk=r.pk).time_seconds for r in (old, played)]

    migration.fill_no_show_times(apps, None)
    migration.fill_no_show_times(apps, None)
    assert times() == [limit, 0]
    migration.clear_no_show_times(apps, None)
    assert times() == [0, 0]
