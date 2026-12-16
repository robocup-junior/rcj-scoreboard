"""View-layer tests for the Rescue Maze tile-by-tile judge scoring page
(rescue/judging_maze.py). Scoring-formula correctness is covered by the
rule graph tests (rescue/tests/test_rules_graph_*.py).
These tests only exercise the view's HTTP contract: permission gating,
locked-run rejection, and that a valid POST recomputes and persists
score/raw_score/judge_log via the stage's rule set (rescue.rules).

Reuses test_maze_map_editor.py's _cms_maze_map_definition fixture (a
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
from rescue.tests.factories import RescueMazeMapFactory, RescueRunFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage
from rescue.tests.views_helpers import _cms_maze_map_definition, _member, _staff

pytestmark = pytest.mark.django_db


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


def test_the_judge_page_gets_each_victims_name_and_state_from_its_element_type(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    tile = resp.context["map_definition"]["cells"]["3,1,0"]["tile"]
    assert tile["victims"]["top"] == "phi"
    assert tile["victimInfo"] == {
        "top": {"name": "PHI victim", "type": "smiley", "state": "harmed"}
    }


def test_judge_maze_post_checkpoint_only_computes_and_persists_score(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = {
        "tiles": {"1,1,0": {"scored_checkpoint": True}},
        "LoPs": 0,
        "misidentification": 0,
        "exitBonus": False,
    }
    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )
    assert resp.status_code in (302, 303)

    run.refresh_from_db()
    # checkpoint scored (+10) is the only contribution: no victims, no
    # kits, no blue visits -> reliability bonus = 0+0+0-0 = 0.
    assert run.score == 10
    assert run.raw_score == 10
    assert run.judge_log["LoPs"] == 0
    assert run.judge_log["tiles"] == payload["tiles"]
    assert run.status == RescueRun.Status.SCORED


def _post_maze(client, payload):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )
    run.refresh_from_db()
    return resp, run


@pytest.mark.parametrize(
    "events",
    [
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
    ],
)
def test_judge_maze_refuses_a_tile_value_that_is_no_whole_number_or_flag(client, events):
    """What is posted is stored as the log and drawn again for the next judge: only numbers and flags
    get in. The log is refused (back to the judge page, nothing scored), as a non-object tile is."""
    resp, run = _post_maze(client, {"tiles": {"3,1,0": events}})
    assert resp.status_code in (302, 303)
    assert "judge" in resp.url
    assert run.status == RescueRun.Status.PENDING
    assert not run.judge_log


def test_a_stored_log_with_old_noise_in_it_is_still_scored_again_and_comes_out_clean(client):
    """Logs saved before the strict reading may hold ``is_linear``, a count that is no number or a
    tile the map lost: re-scoring reads them as it always did and stores only numbers and flags."""
    from rescue.rules import rescore

    _resp, run = _post_maze(client, {"tiles": {"1,1,0": {"scored_checkpoint": True}}})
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


def test_the_rules_preview_reads_an_old_stored_log_as_a_re_score_does(client):
    from rescue.rules import preview
    from rescue.rules.service import rule_set_for

    _resp, run = _post_maze(client, {"tiles": {"1,1,0": {"scored_checkpoint": True}}})
    run.judge_log = {"tiles": {"1,1,0": {"scored_checkpoint": True, "is_linear": False}}, "LoPs": 0}
    run.save()
    rule_set = rule_set_for(run.stage)
    tried = preview.try_it(rule_set, rule_set.definition, str(run.pk))
    assert "error" not in tried and tried["score"] == 10


def test_judge_maze_refuses_a_tile_the_map_does_not_have(client):
    resp, run = _post_maze(client, {"tiles": {"<img>": {"scored_checkpoint": True}}})
    assert "judge" in resp.url and run.status == RescueRun.Status.PENDING


@pytest.mark.parametrize("tile_events", [["scored_checkpoint"], "x", 1])
def test_judge_maze_rejects_non_object_tile(client, tile_events):
    resp, run = _post_maze(client, {"tiles": {"1,1,0": tile_events}})
    assert resp.status_code in (302, 303)
    assert "judge" in resp.url
    assert run.score == 0
    assert run.status == RescueRun.Status.PENDING


def test_judge_maze_post_victim_rescue_with_kit_scores_correctly(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = {
        "tiles": {
            "3,1,0": {
                "scored_victims": {"top": True},
                "rescue_kits": {"top": 1},
            }
        },
        "LoPs": 0,
        "misidentification": 0,
        "exitBonus": False,
    }
    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )
    assert resp.status_code in (302, 303)

    run.refresh_from_db()
    # PHI on a tile next to the outer wall: the map makes it linear -> +5 victim score; 1 kit -> +10
    # kit score; reliability bonus = 1*10 + min(1,8)*10 + 0 - 0 = 20.
    # Total: 5 + 10 + 20 = 35 (a judge cannot change it any more).
    assert run.score == 35
    assert run.raw_score == 35


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW])
def test_judge_maze_post_rejected_when_locked(client, locked_status):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=locked_status, score=42, raw_score=42)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps({"tiles": {}, "LoPs": 0})},
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.score == 42


def test_judge_maze_post_refused_when_run_was_signed_after_page_load(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.RUNNING)
    client.force_login(_staff(tournament, "rescue.committee"))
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


def test_judge_maze_get_locked_run_shows_readonly_notice(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SIGNED)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content


def test_judge_maze_get_rejected_for_line_stage():
    """RescueRunJudgeMazeView must 404 on a Line-typed stage -- confirms
    JudgeRunViewBase's stage_type gate."""
    from django.test import Client

    from rescue.tests.factories import RescueMapFactory
    from rescue.tests.views_helpers import _run_stage, _staff

    tournament = TournamentFactory(is_public=False)
    line_stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=line_stage)
    run = RescueRunFactory(stage=line_stage, map=map_)
    client = Client()
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, line_stage.league, line_stage, run))
    assert resp.status_code == 404


def test_judge_maze_get_run_without_map_says_so(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))

    assert resp.status_code == 200
    assert b"This run has no map yet" in resp.content
