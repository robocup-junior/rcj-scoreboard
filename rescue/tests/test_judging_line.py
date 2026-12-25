"""View-layer tests for the Rescue Line tile-by-tile judge scoring page
(rescue/judge/views.py). The expected scores are hand-computed from the
bundled Rescue Line 2026 rules (the arithmetic is in each test). These tests exercise the view's HTTP contract (permission gating,
locked-run rejection, persisted score/raw_score/judge_log/status) and the
server-side rebuild of the scorable path from the stored map.
"""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory, UserFactory
from rescue.models import RescueRun, RunPerson
from rescue.rules.adapters.line import build_line_path_tiles
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _member,
    _run_stage,
    _staff,
)
from tests.helpers import give_permission
from tests.world import module_world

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


def _post(client, tournament, stage, run, payload):
    return client.post(
        _judge_url(tournament, stage.league, stage, run),
        {"judge_log_json": json.dumps(payload)},
    )


def build_world():
    """A Line stage, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    return (
        tournament,
        stage,
        _member(tournament, TournamentMembership.Role.HOST),
        _staff(tournament, "rescue.committee"),
    )


world = module_world(build_world)


def _run(world, definition=None, status=RescueRun.Status.PENDING, **extra):
    _tournament, stage, *_ = world
    map_ = RescueMapFactory(stage=stage, definition=definition or _map_with_two_checkpoints())
    return RescueRunFactory(stage=stage, map=map_, status=status, **extra)


def _score(client, world, run, tiles, **payload):
    """Post the judge log and return the run's raw score."""
    tournament, stage, *_ = world
    _post(client, tournament, stage, run, {"tiles": tiles, **payload})
    run.refresh_from_db()
    return run.raw_score


@pytest.mark.sweep
def test_a_judge_post_computes_and_persists_the_score_from_the_stored_map(client, world):
    tournament, stage, host, _committee = world
    client.force_login(host)
    run = _run(world)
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

    # Source initRunData.js lists every checkpoint (scored or not), so an unreached CP1
    # contributes 0 but CP2's distance is measured from CP1. Rescue Line 2026 pays every stretch,
    # reached or not: stretch 1 = 1 tile * 5, stretch 2 = (4-1) = 3 tiles * 5 -> 20; showed up +5.
    run = _run(world)
    assert _score(client, world, run, {"4": ["checkpoint"]}, LoPs=[0, 0]) == 25
    # CP1's 3 LoPs pay 0 per tile on stretch 1 and do not touch stretch 2: 0 + 15, +5 showed up.
    run = _run(world)
    assert _score(client, world, run, {"4": ["checkpoint"]}, LoPs=[3, 0]) == 20
    # No usable LoPs read as 0: stretches 1 * 5 + 3 * 5 = 20, showed up +5.
    run = _run(world)
    assert _score(client, world, run, {"1": ["checkpoint"]}, LoPs={"0": 1}) == 25

    # a tile crossed in two directions scores per direction: west to east over the crossing
    # (position 1), round the block, then south to north (position 5)
    rows = [". goal .", "h* cross ws", ". en wn"]
    run = _run(world, line_doc(rows, {(1, 0): {"checkpoint": True}}))
    # 2 intersections x 10 = 20; the one stretch (path index 6, 0 -> 6 = 6 tiles) pays 6 * 5 = 30
    # although its checkpoint is not ticked; showed up +5 -> 55.
    assert _score(client, world, run, {"1": ["intersection"], "5": ["intersection"]}) == 55
    assert _score(client, world, run, {"1": ["intersection"]}) == 45  # 1 x 10 + 30 + 5

    # rescues are capped at the map's victim counts
    definition = _map_with_two_checkpoints()
    definition["victims"] = {"live": 1, "dead": 1}
    run = _run(world, definition)
    rescued = [{"victimType": "LIVE", "zoneType": "GREEN"}] * 3
    rescued += [{"victimType": "DEAD", "zoneType": "RED"}] * 2
    assert _score(client, world, run, {}, LoPs=[0, 0, 0], showedUp=True, rescueOrder=rescued) == 25
    # Capped to 1 LIVE + 1 DEAD, in that order. The live victim counts (x1.4); the dead one
    # counts only after 2 live ones (the graph assumes 2 per field), so it does not.
    # Raw: stretches (1 + 3 tiles) * 5 = 20, showed up +5 = 25; 25 * 1.4 = 35.
    assert run.score == 35
    assert len(run.judge_log["rescueOrder"]) == 2


@pytest.mark.sweep
def test_judge_line_same_direction_repeat_lists_the_hazard_once():
    # start and exit are one tile: out east, into the zone (the row below), back the same way
    marks = {(2, 0): {"zone_entrance": "south"}, (0, 0): {"zone_exit": "south"}}
    doc = line_doc(
        ["ws_e* h ws", ". . ."], {(1, 0): {"obstacle": 1}, **marks}, walls=[(1, 1, "north")]
    )
    path = build_line_path_tiles(doc)
    assert [e["key"] for e in path] == ["0,0,0", "1,0,0", "2,0,0"] * 2
    assert [e["index"] for e in path if any(i["item"] == "obstacle" for i in e["items"])] == [1]


def test_build_line_path_tiles_entry_rules_collapse_consecutive_ramps():
    doc = line_doc(["h* h h h"], {(1, 0): {"ramp": True}, (2, 0): {"ramp": True}})

    def ramp_positions(path):
        return [e["index"] for e in path for it in e["items"] if it["item"] == "ramp"]

    assert ramp_positions(build_line_path_tiles(doc)) == [1, 2]
    assert ramp_positions(build_line_path_tiles(doc, entry_rules=True)) == [2]


TILES_NOT_ON_THE_MAP = [
    {"0": ["checkpoint"]},  # no checkpoint on that path position
    {"9": ["checkpoint"]},  # path index out of range
    {"1,0,0": ["checkpoint"]},  # not a path index
    {"1": "checkpoint"},  # not a list
    {"1": [{"item": "checkpoint", "scored": "1"}]},  # not an item name
    ["checkpoint"],  # not an object
]


def test_a_judge_post_is_refused_for_items_not_on_the_map_for_a_locked_run_and_for_no_map(
    client, world
):
    tournament, stage, host, committee = world
    client.force_login(host)
    run = _run(world)
    for tiles in TILES_NOT_ON_THE_MAP:
        resp = _post(client, tournament, stage, run, {"tiles": tiles, "LoPs": [0, 0]})
        assert resp.status_code == 409, tiles
        # what was entered is shown next to the refusal, not lost
        assert json.loads(resp.context["draft"]["Judge log"])["tiles"] == tiles
        run.refresh_from_db()
        assert run.score == 0 and run.status == RescueRun.Status.PENDING, tiles

    for locked_status in (RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW):
        locked = _run(world, status=locked_status, score=42, raw_score=42)
        resp = _post(
            client, tournament, stage, locked, {"tiles": {}, "LoPs": [], "rescueOrder": []}
        )
        assert resp.status_code in (302, 303)
        locked.refresh_from_db()
        assert locked.score == 42  # untouched

    nomap = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    resp = _post(client, tournament, stage, nomap, {"tiles": {}, "LoPs": [0], "showedUp": True})
    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors[-1:] == ["This run has no map yet, so it cannot be scored."]
    nomap.refresh_from_db()
    assert (nomap.status, nomap.judge_log) == (RescueRun.Status.PENDING, {})

    client.force_login(committee)  # a run signed after the page was loaded
    running = _run(world, status=RescueRun.Status.RUNNING)
    url = _judge_url(tournament, stage.league, stage, running)
    assert client.get(url).context["locked"] is False
    signed = RescueRun.objects.get(pk=running.pk)
    signed.status = RescueRun.Status.SIGNED
    signed.score = signed.raw_score = 42
    signed.save()
    resp = client.post(
        url, {"judge_log_json": json.dumps({"tiles": {"1": ["checkpoint"]}, "showedUp": True})}
    )
    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors[-1:] == ["This run is locked and can no longer be judged."]
    running.refresh_from_db()
    assert (running.status, running.score, running.judge_log) == (RescueRun.Status.SIGNED, 42, {})


@pytest.mark.sweep
def test_the_judge_page_of_a_locked_run_or_a_run_without_a_map_says_what_is_wrong(client, world):
    tournament, stage, _host, committee = world
    client.force_login(committee)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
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

    signed = _run(world, status=RescueRun.Status.SIGNED)
    resp = client.get(_judge_url(tournament, stage.league, stage, signed))
    assert resp.status_code == 200
    assert b"no longer be scored" in resp.content
    assert b"Signed" in resp.content

    # the stage has a map by now (the signed run made one), the run has none yet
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
