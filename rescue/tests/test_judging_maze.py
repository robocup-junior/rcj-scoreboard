"""View-layer tests for the Rescue Maze tile-by-tile judge scoring page
(rescue/judging_maze.py). Scoring-formula correctness is covered
separately in rescue/tests/test_judging.py (pure-function, no DB); these
tests only exercise the view's HTTP contract: permission gating,
locked-run rejection, and that a valid POST recomputes and persists
score/raw_score/judge_log via rescue.judging.calculate_maze_score.

Reuses test_maze_map_editor.py's _cms_maze_map_definition fixture (a
real, already-verified 2x2 maze: checkpoint at 1,1,0; a PHI victim on
the top edge of 3,1,0; a black tile at 1,3,0; a plain tile at 3,3,0).
"""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory, UserFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueMazeMapFactory, RescueRunFactory
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition, _maze_stage
from rescue.tests.test_views import _member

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


def test_judge_maze_get_renders_for_editor(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"Finish" in resp.content
    assert b"1,1,0" in resp.content  # checkpoint tile key rendered


def test_judge_maze_get_rejected_for_unaffiliated_user(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_)
    client.force_login(UserFactory())

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code in (403, 404)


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
    "noise",
    [
        {"rescue_kits": {"top": "x"}, "blue_visits": "abc"},
        {"rescue_kits": [1], "blue_visits": [1]},
        {"rescue_kits": {"top": None}, "blue_visits": None},
    ],
)
def test_judge_maze_non_numeric_counts_score_as_zero(client, noise):
    _resp, baseline = _post_maze(client, {"tiles": {"3,1,0": {"scored_victims": {"top": True}}}})

    resp, run = _post_maze(
        client, {"tiles": {"3,1,0": {"scored_victims": {"top": True}, **noise}}, "LoPs": "x"}
    )
    assert resp.status_code in (302, 303)
    assert run.status == RescueRun.Status.SCORED
    assert run.score == baseline.score


def test_judge_maze_non_object_scored_victims_count_nothing(client):
    resp, run = _post_maze(client, {"tiles": {"3,1,0": {"scored_victims": ["top"]}}})
    assert resp.status_code in (302, 303)
    assert run.score == 0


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
                "is_linear": False,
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
    # PHI, floating (is_linear=False) -> +15 victim score; 1 kit -> +10
    # kit score; reliability bonus = 1*10 + min(1,8)*10 + 0 - 0 = 20.
    # Total: 15 + 10 + 20 = 45.
    assert run.score == 45
    assert run.raw_score == 45


def test_judge_maze_post_rejected_for_unaffiliated_user(client):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(UserFactory())

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps({"tiles": {}, "LoPs": 0})},
    )
    assert resp.status_code in (403, 404)
    run.refresh_from_db()
    assert run.score == 0


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED])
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
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))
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
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content


def test_judge_maze_get_rejected_for_line_stage():
    """RescueRunJudgeMazeView must 404 on a Line-typed stage -- confirms
    _require_maze_stage actually gates the rescue_type, mirroring Line's
    own _require_line_stage guard."""
    from django.test import Client

    from rescue.tests.factories import RescueMapFactory
    from rescue.tests.test_views import _run_stage

    tournament = TournamentFactory(is_public=False)
    line_stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=line_stage)
    run = RescueRunFactory(stage=line_stage, map=map_)
    client = Client()
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, line_stage.league, line_stage, run))
    assert resp.status_code == 404
