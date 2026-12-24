"""Re-scoring judged runs on purpose: the reason, the audit line, signed runs, selected runs."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import UserFactory
from rescue.models import RescueRun
from rescue.rules import rescore
from rescue.rules.service import rule_set_for
from rescue.run_page import run_url
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import (
    PAYLOAD,
    host_client,
    rules_stage,
    scored_run,
    stage_url,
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


def _signed(stage):
    run = scored_run(stage)
    run.status = SIGNED
    run.save()
    return run


def _post(client, stage, data):
    url = stage_url("rescue:stage_rescore", stage)
    seen = client.get(url + "?" + "&".join(f"{k}={v}" for k, v in data.items() if k != "reason"))
    return client.post(url, {"rules_hash": seen.context["rules_hash"], **data})


@pytest.mark.sweep
def test_a_judged_run_re_scored_after_a_rule_fix_changes_and_leaves_an_audit_line(client, small):
    stage = small
    host_client(client, stage.league.tournament)
    run = scored_run(stage)
    _fix_rules(stage)
    refused = _post(client, stage, {"judged": "1", "reason": "  "})
    assert refused.status_code == 400
    assert refused.context["reason_error"]
    run.refresh_from_db()
    assert run.score == 25
    too_long = _post(client, stage, {"judged": "1", "reason": "x" * 501})
    assert too_long.status_code == 400

    resp = _post(client, stage, {"judged": "1", "reason": "Bonus was 5, the rules say 7"})
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.score == 27
    entry = (
        LogEntry.objects.filter(content_type__model="rescuerun", object_pk=str(run.pk))
        .filter(action=LogEntry.Action.UPDATE)
        .latest("timestamp")
    )
    assert entry.changes["score"] == ["25", "27"]
    assert entry.additional_data["reason"] == "Bonus was 5, the rules say 7"
    assert entry.actor == resp.wsgi_request.user
    (done,) = run.judge_log["rescored"]
    assert done["reason"] == "Bonus was 5, the rules say 7"
    assert done["by"]["id"] == entry.actor.pk and done["by"]["name"]
    assert (done["old"]["score"], done["new"]["score"]) == (25, 27)
    assert (done["rule_version"], done["after_signing"]) == (2, False)


@pytest.mark.sweep
def test_a_signed_run_is_re_scored_only_when_signed_runs_are_included_and_keeps_its_status(
    client, small
):
    stage = small
    host_client(client, stage.league.tournament)
    run = _signed(stage)
    _fix_rules(stage)
    (row,) = rescore.plan(stage, judged=True)
    assert row.new is None and row.why.startswith("Signed")
    assert _post(client, stage, {"judged": "1", "reason": "r"}).status_code == 302
    run.refresh_from_db()
    assert run.score == 25 and "rescored" not in run.judge_log

    resp = _post(
        client, stage, {"judged": "1", "include_signed": "1", "reason": "Wrong bonus value"}
    )
    assert resp.status_code == 302
    run.refresh_from_db()
    assert (run.status, run.score) == (SIGNED, 27)
    assert rescore.after_signing(run)["reason"] == "Wrong bonus value"
    page = client.get(run_url(run))
    assert page.context["rescored"]["new"]["score"] == 27


@pytest.mark.sweep
def test_a_run_corrected_by_hand_is_re_scored_only_with_signed_runs_included(small):
    stage = small
    run = scored_run(stage)
    run.score = 99
    run.save()
    _fix_rules(stage)
    assert [r.new for r in rescore.plan(stage, judged=True)] == [None]
    (row,) = rescore.plan(stage, judged=True, include_signed=True)
    assert row.new["score"] == 27
    assert not rescore.after_signing(run)


@pytest.mark.sweep
def test_selected_runs_are_re_scored_and_the_others_keep_their_scores(client, small):
    stage = small
    host_client(client, stage.league.tournament)
    first, second = scored_run(stage), scored_run(stage)
    _fix_rules(stage)
    resp = _post(client, stage, {"runs": first.pk, "reason": "Only this one"})
    assert resp.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.score, second.score) == (27, 25)
    assert [r.run for r in rescore.plan(stage, run_ids=[second.pk])] == [second]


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


def test_a_run_being_judged_is_not_re_scored_before_the_judge_submits_it():
    stage = rules_stage()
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


def test_a_run_signed_again_after_a_re_score_no_longer_says_re_scored_after_signing():
    entry = {"after_signing": True, "at": "2026-12-01T10:00:00+00:00"}
    run = RescueRun(status=RescueRun.Status.SIGNED, judge_log={"rescored": [entry]})
    for submitted, shown in (
        ("2026-12-01T09:00:00+00:00", entry),
        ("2026-12-02T09:00:00+00:00", None),
    ):
        run.judge_log["submitted"] = {"at": submitted}
        assert rescore.after_signing(run) == shown
