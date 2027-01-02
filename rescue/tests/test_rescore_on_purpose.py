"""Re-scoring judged runs on purpose: the reason, the audit line, signed runs, selected runs."""

import pytest

from core.tests.factories import UserFactory
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueRun
from rescue.rules import rescore
from rescue.rules.service import rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.rules_helpers import (
    PAYLOAD,
    host_client,
    rules_stage,
    scored_run,
    stage_url,
    use_definition,
)
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage
from tests.world import module_world

pytestmark = pytest.mark.django_db

SIGNED = RescueRun.Status.SIGNED


def build_small():
    return rules_stage()


small = module_world(build_small)  # a stage on the small hand-built rules, built once


def _fix_rules(stage, bonus="7"):
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "bonus", value=bonus)
    rule_set.save()


def test_the_runs_pages_rescore_action_opens_the_confirm_page_for_the_ticked_runs(client, small):
    stage = small
    host_client(client, stage.league.tournament)
    run = scored_run(stage)
    resp = client.post(
        stage_url("rescue:stage_runs", stage), {"action": "rescore", "run_id": [run.pk]}
    )
    assert resp.status_code == 302
    assert resp.url == f"{stage_url('rescue:stage_rescore', stage)}?runs={run.pk}"


def test_no_show_and_runs_without_a_judge_log_are_listed_and_left_alone(small):
    stage = small
    scored = scored_run(stage)
    no_show = RescueRunFactory(
        stage=stage,
        map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints()),
        status=RescueRun.Status.NO_SHOW,
        judge_log={"no_show": True},
    )
    by_hand = RescueRunFactory(
        stage=stage,
        map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints()),
        score=40,
        status=RescueRun.Status.SCORED,
    )
    _fix_rules(stage)
    rows = {r.run.pk: r for r in rescore.plan(stage, judged=True, include_signed=True)}
    assert rows[no_show.pk].new is None and rows[by_hand.pk].new is None
    assert rows[scored.pk].new["score"] == 27
    assert rescore.apply(stage, user=UserFactory(), reason="r", judged=True) == 1
    for run, score in ((no_show, 0), (by_hand, 40)):
        run.refresh_from_db()
        assert run.score == score and "rescored" not in (run.judge_log or {})


def test_a_judge_log_v2_is_re_scored_with_what_only_the_server_wrote_kept(small):
    """Only a submitted run; a later signature clears "re-scored after signing"."""
    stage = small
    run = scored_run(stage)
    run.judge_log = {
        "v": 2,
        "inputs": {},
        "clock": {"seconds": 60},
        "submitted": {"by": 7, "at": "2026-12-17T10:00:00+00:00"},
    }
    run.status = SIGNED
    run.save()
    _fix_rules(stage)
    user = UserFactory()
    assert rescore.apply(stage, user=user, reason="r", judged=True, include_signed=True) == 1
    run.refresh_from_db()
    assert run.score == 27
    assert run.judge_log["submitted"]["by"] == 7
    assert run.judge_log["earned"]["score"] == 27
    assert [e["after_signing"] for e in run.judge_log["rescored"]] == [True]

    run.delete()
    run = scored_run(stage)
    run.status = RescueRun.Status.RUNNING
    run.save()
    assert rescore.plan(stage, judged=True) == []
    # nor is a draft that staff marked Scored: the typed score stays
    run.status = RescueRun.Status.SCORED
    del run.judge_log["submitted"]
    run.save()
    (row,) = rescore.plan(stage, judged=True, include_signed=True)
    assert row.new is None and "not submitted" in row.why

    entry = {"after_signing": True, "at": "2026-12-01T10:00:00+00:00"}
    run = RescueRun(status=RescueRun.Status.SIGNED, judge_log={"rescored": [entry]})
    for submitted, shown in (
        ("2026-12-01T09:00:00+00:00", entry),
        ("2026-12-02T09:00:00+00:00", None),
    ):
        run.judge_log["submitted"] = {"at": submitted}
        assert rescore.after_signing(run) == shown


def test_the_maps_hook_scores_a_run_against_the_map_it_is_given():
    stage = _run_stage()
    reached = {"reached": {"cp:1": True, "cp:2": True}}
    run = scored_run(stage, {**PAYLOAD, "controls": reached})
    plain = RescueMapFactory(stage=stage)  # no checkpoints
    (row,) = rescore.plan(stage, judged=True, maps={run.map_id: plain})
    assert row.run.map == plain
    assert row.new is None or row.new["score"] != run.score
    (kept,) = rescore.plan(stage, judged=True)
    assert kept.new is not None and kept.new["score"] == run.score


def test_a_question_added_later_that_scores_nothing_changes_no_re_scored_run():
    """It is not in the frozen layout judging scores with, so a tile only it was answered on is no
    row of a tile rule: re-scoring reads the same layout."""
    b = GraphBuilder("maze", "Tile rule")
    b.add("hits", "count", "Hits")
    b.link("hits.count", "final.score")
    stage = _run_stage(stage_type=RESCUE_STAGE_TYPE_MAZE)
    rule_set = use_definition(stage, b.graph)
    every_tile = {"not": {"is": {"map": "kind"}, "value": "black"}}
    rule = {"id": "a", "if": every_tile, "op": "add", "input": "hits", "n": 5, "scope": "tile"}
    rule_set.layout = {**rule_set.effective_layout(), "score_rules": [rule]}
    rule_set.save()
    version = rule_set.current_version()

    seen = {"label": "Seen", "kind": "yesno", "per": "tile"}
    rule_set.layout["controls"] = {**rule_set.layout["controls"], "seen": seen}
    rule_set.save()
    assert rule_set.current_version() == version
    definition = maze_document(size=(2, 2, 1), placed=[("blue", 1, 0, 0)])
    run = RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage, definition=definition))
    log = {**PAYLOAD, "controls": {"seen": {"1,0,0": True}}, "submitted": {"by": {"id": 0}}}
    for name, value in score_run(run, log).items():
        setattr(run, name, value)
    assert run.judge_log["controls"] == log["controls"]  # the answer is kept, not refused
    run.judge_log["submitted"] = {"by": {"id": 0}, "at": "2026-12-17T10:00:00+00:00"}
    run.status = RescueRun.Status.SCORED
    run.save()
    (row,) = rescore.plan(stage, judged=True)
    assert (run.score, row.new["score"]) == (0, 0)
