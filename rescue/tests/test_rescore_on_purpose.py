"""Re-scoring judged runs on purpose: the reason, the audit line, signed runs, selected runs."""

import pytest

from core.tests.factories import UserFactory
from rescue.models import RescueRun
from rescue.rules import rescore
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import host_client, rules_stage, scored_run, stage_url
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


def test_a_judge_log_v2_is_re_scored_with_its_signatures_kept(small):
    stage = small
    run = scored_run(stage)
    run.judge_log = {
        "v": 2,
        "inputs": {},
        "clock": {"seconds": 60},
        "signatures": {"judge": "J. Smith"},
    }
    run.status = SIGNED
    run.save()
    _fix_rules(stage)
    user = UserFactory()
    assert rescore.apply(stage, user=user, reason="r", judged=True, include_signed=True) == 1
    run.refresh_from_db()
    assert run.score == 27
    assert run.judge_log["signatures"] == {"judge": "J. Smith"}
    assert run.judge_log["earned"]["score"] == 27
    assert [e["after_signing"] for e in run.judge_log["rescored"]] == [True]


def test_the_maps_hook_scores_a_run_against_the_map_it_is_given():
    stage = _run_stage()
    run = scored_run(stage)
    plain = RescueMapFactory(stage=stage)  # no checkpoints
    (row,) = rescore.plan(stage, judged=True, maps={run.map_id: plain})
    assert row.run.map == plain
    assert row.new is None or row.new["score"] != run.score
    (kept,) = rescore.plan(stage, judged=True)
    assert kept.new is not None and kept.new["score"] == run.score
