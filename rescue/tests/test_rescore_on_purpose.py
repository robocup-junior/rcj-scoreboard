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
from rescue.tests.rules_helpers import host_client, rules_stage, scored_run, stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage
from tests.helpers import change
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
    change(run, status=SIGNED)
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
    change(run, score=99)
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


@pytest.mark.parametrize("judged", [False, True])
def test_no_show_and_runs_without_a_judge_log_are_listed_and_left_alone(small, judged):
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
    assert rescore.stale_count(stage) == 1
    rows = {r.run.pk: r for r in rescore.plan(stage, judged=judged, include_signed=True)}
    assert (no_show.pk in rows) is judged  # it has no rules to be older than
    assert all(row.new is None for pk, row in rows.items() if pk != scored.pk)
    assert "No judge log" in rows[by_hand.pk].why
    assert rows[scored.pk].new["score"] == 27
    assert rescore.apply(stage, user=UserFactory(), reason="r", judged=judged) == 1
    assert rescore.stale_count(stage) == 0
    scored.refresh_from_db()
    assert (scored.score, scored.rule_version.number) == (27, 2)
    assert [e["reason"] for e in scored.judge_log["rescored"]] == ["r"]
    for run, score in ((no_show, 0), (by_hand, 40)):
        run.refresh_from_db()
        assert run.score == score and "rescored" not in (run.judge_log or {})


def test_a_judge_log_v2_is_re_scored_with_its_signatures_kept(small):
    stage = small
    run = scored_run(stage)
    change(
        run,
        judge_log={
            "v": 2,
            "inputs": {},
            "clock": {"seconds": 60},
            "signatures": {"judge": "J. Smith"},
        },
        status=SIGNED,
    )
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
