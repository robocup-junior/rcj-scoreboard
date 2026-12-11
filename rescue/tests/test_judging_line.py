"""View-layer tests for the Rescue Line tile-by-tile judge scoring page
(rescue/judging_line.py). Scoring-formula correctness is covered
separately in rescue/tests/test_judging.py (pure-function, no DB);
these tests exercise the view's HTTP contract (permission gating,
locked-run rejection, persisted score/raw_score/judge_log/status) and the
server-side rebuild of the scorable path from the stored map.
"""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory, UserFactory
from rescue.judging_line import build_line_path_tiles
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import _cms_map_definition, _member, _run_stage, _staff
from tests.helpers import give_permission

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


def _line_tile(x, index, *, checkpoint=False, intersections=0, ramp=False):
    return {
        "x": x,
        "y": 0,
        "z": 0,
        "rot": 0,
        "tileType": {
            "_id": f"t{x}",
            "image": f"t{x}.png",
            "gaps": 0,
            "intersections": intersections,
            "seesaw": 0,
            "paths": [],
        },
        "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": ramp},
        "checkPoint": checkpoint,
        "index": index,
        "next": [],
        "next_dir": [],
    }


def _post(client, tournament, stage, run, payload):
    return client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )


def _scored_setup(client, definition):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=definition)
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return tournament, stage, run


def test_judge_line_post_computes_and_persists_score(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = {
        "tiles": {"1": ["checkpoint"], "4": ["checkpoint"]},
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
    assert run.status == RescueRun.Status.SCORED


def test_judge_line_unscored_checkpoint_still_advances_segment(client):
    """Source initRunData.js lists every checkpoint (scored or not), so an
    unreached CP1 contributes 0 but CP2's distance is measured from CP1."""
    tournament, stage, run = _scored_setup(client, _map_with_two_checkpoints())

    _post(client, tournament, stage, run, {"tiles": {"4": ["checkpoint"]}, "LoPs": [0, 0]})
    run.refresh_from_db()
    # CP1 -> 0; CP2: (4-1)*5 = 15; +5 -> 20.
    assert run.raw_score == 20


def test_judge_line_unscored_checkpoint_charges_lops_to_its_own_segment(client):
    tournament, stage, run = _scored_setup(client, _map_with_two_checkpoints())

    _post(client, tournament, stage, run, {"tiles": {"4": ["checkpoint"]}, "LoPs": [3, 0]})
    run.refresh_from_db()
    # CP1's 3 LoPs do not reduce CP2's segment: 15 + 5.
    assert run.raw_score == 20


def test_judge_line_tile_crossed_twice_scores_per_visit(client):
    definition = _cms_map_definition(
        tiles={
            "0,0,0": _line_tile(0, [0]),
            "1,0,0": _line_tile(1, [1, 3], intersections=1),
            "2,0,0": _line_tile(2, [2]),
            "3,0,0": _line_tile(3, [4], checkpoint=True),
        },
        victims={"live": 0, "dead": 0},
        EvacuationAreaLoPIndex=0,
    )
    tournament, stage, run = _scored_setup(client, definition)

    _post(client, tournament, stage, run, {"tiles": {"1": ["intersection"], "3": ["intersection"]}})
    run.refresh_from_db()
    assert run.raw_score == 25  # 2 x 10 + 5

    _post(client, tournament, stage, run, {"tiles": {"1": ["intersection"]}})
    run.refresh_from_db()
    assert run.raw_score == 15


@pytest.mark.parametrize(
    "tiles",
    [
        {"0": ["checkpoint"]},  # no checkpoint on that path position
        {"9": ["checkpoint"]},  # path index out of range
        {"1,0,0": ["checkpoint"]},  # not a path index
        {"1": "checkpoint"},  # not a list
        {"1": [{"item": "checkpoint", "scored": "1"}]},  # not an item name
        ["checkpoint"],  # not an object
    ],
)
def test_judge_line_rejects_items_not_on_the_map(client, tiles):
    tournament, stage, run = _scored_setup(client, _map_with_two_checkpoints())

    resp = _post(client, tournament, stage, run, {"tiles": tiles, "LoPs": [0, 0]})
    assert resp.status_code in (302, 303)
    assert resp.url == _judge_url(tournament, stage.league, stage, run)
    run.refresh_from_db()
    assert run.score == 0
    assert run.status == RescueRun.Status.PENDING


def test_judge_line_malformed_lops_do_not_error(client):
    tournament, stage, run = _scored_setup(client, _map_with_two_checkpoints())

    resp = _post(client, tournament, stage, run, {"tiles": {"1": ["checkpoint"]}, "LoPs": {"0": 1}})
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.raw_score == 10


def test_judge_line_caps_rescues_at_map_victim_counts(client):
    definition = _map_with_two_checkpoints()
    definition["victims"] = {"live": 1, "dead": 1}
    tournament, stage, run = _scored_setup(client, definition)

    _post(
        client,
        tournament,
        stage,
        run,
        {
            "tiles": {},
            "LoPs": [0, 0, 0],
            "showedUp": True,
            "rescueOrder": [{"victimType": "LIVE", "zoneType": "GREEN"}] * 3
            + [{"victimType": "DEAD", "zoneType": "RED"}] * 2,
        },
    )
    run.refresh_from_db()
    # Only 1 LIVE + 1 DEAD count: 5 * 1.4 * 1.4 = 9.8 -> 10.
    assert run.raw_score == 5
    assert run.score == 10
    assert len(run.judge_log["rescueOrder"]) == 2


def test_build_line_path_tiles_entry_rules_collapse_consecutive_ramps():
    definition = {
        "tiles": {
            "0,0,0": _line_tile(0, [0]),
            "1,0,0": _line_tile(1, [1], ramp=True),
            "2,0,0": _line_tile(2, [2], ramp=True),
            "3,0,0": _line_tile(3, [3]),
        }
    }

    def ramp_positions(path):
        return [e["index"] for e in path for it in e["items"] if it["item"] == "ramp"]

    assert ramp_positions(build_line_path_tiles(definition)) == [1, 2]
    assert ramp_positions(build_line_path_tiles(definition, entry_rules=True)) == [2]


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW])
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


def test_judge_line_post_refused_when_run_was_signed_after_page_load(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.RUNNING)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _judge_url(tournament, stage.league, stage, run)
    assert client.get(url).context["locked"] is False

    signed = RescueRun.objects.get(pk=run.pk)
    signed.status = RescueRun.Status.SIGNED
    signed.score = signed.raw_score = 42
    signed.save()

    resp = client.post(
        url,
        {"judge_log_json": json.dumps({"tiles": {"1": ["checkpoint"]}, "showedUp": True})},
    )

    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors == ["This run is locked and can no longer be judged."]
    run.refresh_from_db()
    assert (run.status, run.score, run.judge_log) == (RescueRun.Status.SIGNED, 42, {})


def test_judge_line_get_locked_run_shows_readonly_notice(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SIGNED)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content


def test_judge_line_get_run_without_map_says_so_and_links_the_run_page(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_judge_url(tournament, stage.league, stage, run))

    assert resp.status_code == 200
    html = resp.content.decode()
    assert "This run has no map yet" in html
    run_page = reverse(
        "rescue:stage_run",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    assert f'href="{run_page}"' in html
    assert "This stage has no maps yet" in html


def test_judge_line_get_run_without_map_tells_a_seated_judge_to_ask_the_organizers(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage)  # the stage has a map, the run has none yet
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")
    client.force_login(judge)

    resp = client.get(_judge_url(tournament, stage.league, stage, run))

    assert resp.status_code == 200
    html = resp.content.decode()
    assert "This run has no map yet" in html
    assert "Ask the organizers to choose its map" in html
    assert "This stage has no maps yet" not in html


def test_judge_line_post_on_run_without_map_is_refused_not_a_500(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = _post(client, tournament, stage, run, {"tiles": {}, "LoPs": [0], "showedUp": True})

    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors == ["This run has no map yet, so it cannot be scored."]
    run.refresh_from_db()
    assert (run.status, run.judge_log) == (RescueRun.Status.PENDING, {})
