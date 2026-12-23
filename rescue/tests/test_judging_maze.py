"""View-layer tests for the Rescue Maze tile-by-tile judge scoring page
(rescue/judging_maze.py). Scoring-formula correctness is covered by the
rule graph tests (rescue/tests/test_rules_graph_*.py).
These tests only exercise the view's HTTP contract: permission gating,
locked-run rejection, and that a valid POST recomputes and persists
score/raw_score/judge_log via the stage's rule set (rescue.rules).

Reuses test_maze_map_editor.py's _maze_map_document fixture (a
real, already-verified 2x2 maze: checkpoint at 1,1,0; a PHI victim on
the top edge of 3,1,0; a black tile at 1,3,0; a plain tile at 3,3,0).
"""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.rules import preview, rescore
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory, RescueRunFactory
from rescue.tests.maze_map_editor_helpers import _maze_map_document, _maze_stage
from rescue.tests.views_helpers import _member, _run_stage, _staff
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A Maze stage with a map, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_maze_map_document())
    host = _member(tournament, TournamentMembership.Role.HOST)
    return tournament, stage, map_, host, _staff(tournament, "rescue.committee")


world = module_world(build_world)


def _judge_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_judge_maze",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _run(world, status=RescueRun.Status.PENDING, **extra):
    _t, stage, map_, _host, _committee = world
    return RescueRunFactory(stage=stage, map=map_, status=status, **extra)


def _post(client, world, run, payload):
    tournament, stage, *_ = world
    return client.post(
        _judge_url(tournament, stage.league, stage, run), {"judge_log_json": json.dumps(payload)}
    )


def test_the_judge_page_names_each_victim_and_a_post_computes_and_persists_the_score(client, world):
    tournament, stage, _map, host, _committee = world
    client.force_login(host)
    run = _run(world)
    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    tile = resp.context["map_definition"]["cells"]["3,1,0"]["tile"]
    assert tile["victims"]["top"] == "phi"
    assert tile["victimInfo"] == {
        "top": {"name": "PHI victim", "type": "smiley", "state": "harmed"}
    }

    payload = {
        "tiles": {"1,1,0": {"scored_checkpoint": True}},
        "LoPs": 0,
        "misidentification": 0,
        "exitBonus": False,
    }
    assert _post(client, world, run, payload).status_code in (302, 303)
    run.refresh_from_db()
    # checkpoint scored (+10) is the only contribution: no victims, no
    # kits, no blue visits -> reliability bonus = 0+0+0-0 = 0.
    assert run.score == 10
    assert run.raw_score == 10
    assert run.judge_log["LoPs"] == 0
    assert run.judge_log["tiles"] == payload["tiles"]
    assert run.status == RescueRun.Status.SCORED

    run = _run(world)
    payload = {
        "tiles": {"3,1,0": {"scored_victims": {"top": True}, "rescue_kits": {"top": 1}}},
        "LoPs": 0,
        "misidentification": 0,
        "exitBonus": False,
    }
    assert _post(client, world, run, payload).status_code in (302, 303)
    run.refresh_from_db()
    # PHI on a tile next to the outer wall: the map makes it linear -> +5 victim score; 1 kit -> +10
    # kit score; reliability bonus = 1*10 + min(1,8)*10 + 0 - 0 = 20.
    # Total: 5 + 10 + 20 = 35 (a judge cannot change it any more).
    assert run.score == 35
    assert run.raw_score == 35


BAD_TILES = [
    {"blue_visits": "<img src=x onerror=alert(1)>"},
    {"blue_visits": "abc"},
    {"blue_visits": 1.5},
    {"blue_visits": -1},
    {"blue_visits": 10**9},
    {"blue_visits": True},
    {"rescue_kits": {"top": '"><script>x()</script>'}},
    {"rescue_kits": {"top": None}},
    {"rescue_kits": [1]},
    {"rescue_kits": {"up": 1}},
    {"scored_victims": ["top"]},
    {"scored_victims": {"top": "yes"}},
    {"scored_checkpoint": "<b>"},
    {"something_else": 1},
]


def test_a_judge_log_that_is_not_whole_numbers_and_flags_on_tiles_of_the_map_is_refused(
    client, world
):
    """What is posted is stored as the log and drawn again for the next judge: only numbers and flags
    get in. The log is refused (back to the judge page, nothing scored), as a non-object tile is."""
    client.force_login(world[3])
    run = _run(world)
    logs = [{"tiles": {"3,1,0": events}} for events in BAD_TILES]
    logs.append({"tiles": {"<img>": {"scored_checkpoint": True}}})  # a tile the map does not have
    logs += [{"tiles": {"1,1,0": tile}} for tile in (["scored_checkpoint"], "x", 1)]  # not objects
    for log in logs:
        resp = _post(client, world, run, log)
        assert resp.status_code in (302, 303), log
        assert "judge" in resp.url, log
        run.refresh_from_db()
        assert run.status == RescueRun.Status.PENDING and not run.judge_log and run.score == 0, log


def test_a_stored_log_with_old_noise_in_it_is_still_scored_again_and_comes_out_clean(client, world):
    """Logs saved before the strict reading may hold ``is_linear``, a count that is no number or a
    tile the map lost: re-scoring and the rules preview read them as they always did and store
    only numbers and flags."""
    client.force_login(world[3])
    run = _run(world)
    _post(client, world, run, {"tiles": {"1,1,0": {"scored_checkpoint": True}}})
    run.refresh_from_db()
    run.judge_log = {
        "tiles": {
            "1,1,0": {"scored_checkpoint": True, "is_linear": False, "blue_visits": "abc"},
            "9,9,0": {"scored_checkpoint": True},
        },
        "LoPs": "x",
    }
    run.save()
    (row,) = [r for r in rescore.plan(run.stage, run_ids=[run.pk], judged=True) if r.run == run]
    assert row.new is not None, row.why
    assert row.new["score"] == run.score  # the checkpoint still counts, the noise counts nothing
    assert row.new["judge_log"]["tiles"] == {"1,1,0": {"scored_checkpoint": True, "blue_visits": 0}}

    run.judge_log = {"tiles": {"1,1,0": {"scored_checkpoint": True, "is_linear": False}}, "LoPs": 0}
    run.save()
    rule_set = rule_set_for(run.stage)
    tried = preview.try_it(rule_set, rule_set.definition, str(run.pk))
    assert "error" not in tried and tried["score"] == 10


@pytest.mark.sweep
def test_a_locked_run_is_not_judged_and_a_run_signed_after_the_page_loaded_is_refused(
    client, world
):
    tournament, stage, _map, host, committee = world
    client.force_login(host)
    for locked_status in (RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW):
        run = _run(world, locked_status, score=42, raw_score=42)
        assert _post(client, world, run, {"tiles": {}, "LoPs": 0}).status_code in (302, 303)
        run.refresh_from_db()
        assert run.score == 42

    client.force_login(committee)
    run = _run(world, RescueRun.Status.RUNNING)
    url = _judge_url(tournament, stage.league, stage, run)
    assert client.get(url).context["locked"] is False
    signed = RescueRun.objects.get(pk=run.pk)
    signed.status = RescueRun.Status.SIGNED
    signed.score = signed.raw_score = 42
    signed.save()
    resp = client.post(url, {"judge_log_json": json.dumps({"tiles": {}, "exitBonus": True})})
    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors == ["This run is locked and can no longer be judged."]
    run.refresh_from_db()
    assert (run.status, run.score, run.judge_log) == (RescueRun.Status.SIGNED, 42, {})

    resp = client.get(url)  # a signed run opens read-only
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content


def test_the_maze_judge_page_says_a_run_has_no_map_and_is_a_404_on_a_line_stage(client, world):
    """RescueRunJudgeMazeView must 404 on a Line-typed stage -- confirms
    JudgeRunViewBase's stage_type gate."""
    tournament, stage, _map, _host, committee = world
    client.force_login(committee)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"This run has no map yet" in resp.content

    line_stage = _run_stage(tournament, league=stage.league)
    line_run = RescueRunFactory(stage=line_stage, map=RescueMapFactory(stage=line_stage))
    resp = client.get(_judge_url(tournament, line_stage.league, line_stage, line_run))
    assert resp.status_code == 404
