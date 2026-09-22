"""View-layer tests for the Rescue Line tile-by-tile judge scoring page
(rescue/judging_line.py). Scoring-formula correctness is covered
separately in rescue/tests/test_judging.py (pure-function, no DB);
these tests only exercise the view's HTTP contract: permission gating,
locked-run rejection, and that a valid POST recomputes and persists
score/raw_score/judge_log via rescue.judging.calculate_line_score.
"""

import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.test_views import _cms_map_definition, _member, _run_stage

pytestmark = pytest.mark.django_db


def _judge_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_judge_line",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _map_with_two_checkpoints():
    """5 tiles on the path (index 0-4), checkpoints at index 1 and 4 --
    same layout as test_judging.py's
    test_line_clean_run_two_checkpoints_no_lops_no_victims, reused here
    so the view test's expected score is independently hand-verifiable
    against that already-verified pure-function scenario."""
    definition = _cms_map_definition(
        tiles={
            "0,0,0": {
                "x": 0,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t0",
                    "image": "t0.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [0],
                "next": [],
                "next_dir": [],
            },
            "1,0,0": {
                "x": 1,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t1",
                    "image": "t1.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [1],
                "next": [],
                "next_dir": [],
            },
            "2,0,0": {
                "x": 2,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t2",
                    "image": "t2.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [2],
                "next": [],
                "next_dir": [],
            },
            "3,0,0": {
                "x": 3,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t3",
                    "image": "t3.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [3],
                "next": [],
                "next_dir": [],
            },
            "4,0,0": {
                "x": 4,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t4",
                    "image": "t4.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [4],
                "next": [],
                "next_dir": [],
            },
        },
        victims={"live": 0, "dead": 0},
        EvacuationAreaLoPIndex=1,
    )
    return definition


def test_judge_line_get_renders_for_editor(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"Finish" in resp.content


def test_judge_line_get_rejected_for_unaffiliated_user(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_)
    client.force_login(_anonymous_user())

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code in (403, 404)


def _anonymous_user():
    from core.tests.factories import UserFactory

    return UserFactory()


def test_judge_line_post_computes_and_persists_score(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = {
        "tiles": {
            "1,0,0": [{"item": "checkpoint", "scored": 1}],
            "4,0,0": [{"item": "checkpoint", "scored": 1}],
        },
        "LoPs": [0, 0],
        "rescueOrder": [],
        "exitBonus": False,
        "showedUp": False,
    }
    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )
    assert resp.status_code in (302, 303)

    run.refresh_from_db()
    # Checkpoint@1: tileCount=1-0=1, LoPs[0]=0 -> 5. Checkpoint@4:
    # tileCount=4-1=3, LoPs[1]=0 -> 15. Baseline +5 (score>0). Total 25.
    assert run.raw_score == 25
    assert run.score == 25
    # Server pads LoPs to max(checkpoint_count + 1, evac_index + 1) = 3
    # (2 checkpoints -> 3 segments; evac_index=1 -> 2) -- extra trailing
    # zero, doesn't affect the checkpoint segments actually scored above.
    assert run.judge_log["LoPs"] == [0, 0, 0]
    assert run.judge_log["tiles"] == payload["tiles"]


def test_judge_line_post_rejected_for_non_editor(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_anonymous_user())

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps({"tiles": {}, "LoPs": [], "rescueOrder": []})},
    )
    assert resp.status_code in (403, 404)
    run.refresh_from_db()
    assert run.score == 0


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED])
def test_judge_line_post_rejected_when_locked(client, locked_status):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=locked_status, score=42, raw_score=42)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps({"tiles": {}, "LoPs": [], "rescueOrder": []})},
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.score == 42  # untouched


def test_judge_line_get_locked_run_shows_readonly_notice(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SIGNED)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content
