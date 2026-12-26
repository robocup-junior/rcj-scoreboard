"""View-layer tests for the Rescue Line tile-by-tile judge scoring page
(rescue/judging_line.py). The expected scores are hand-computed from the
bundled Rescue Line 2026 rules (the arithmetic is in each test). These tests exercise the view's HTTP contract (permission gating,
locked-run rejection, persisted score/raw_score/judge_log/status) and the
server-side rebuild of the scorable path from the stored map.
"""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.rules.adapters.line import build_line_path_tiles
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _member,
    _run_stage,
    _staff,
)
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
        assert resp.status_code in (302, 303), tiles
        assert resp.url == _judge_url(tournament, stage.league, stage, run), tiles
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
