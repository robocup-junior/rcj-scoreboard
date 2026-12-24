"""Signing and Submit on the judge pages: the signatures' rules, the lock, and the score the new
path stores."""

import copy

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.activity.audit import REDACTED
from core.rule_graph import model
from core.rule_graph.evaluate import evaluate
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.judge import flow, signing
from rescue.judge.models import RunSignature
from rescue.judge.values import build_values
from rescue.maps import model as map_model
from rescue.models import RescueRun
from rescue.rules.layout import model as layout_model
from rescue.rules.rescore import plan, stale_count
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.judge_views_helpers import LOG, JudgedRun, png_url, saved, send
from rescue.tests.maze_map_editor_helpers import maze_document, use_rule_set
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

JUDGE = {"role": "judge", "name": "Jo Judge", "image": ""}
CAPTAIN = {"role": "captain", "name": "Cap Tain", "agrees": True}


def error_of(response) -> str:
    assert response.status_code == 400, response.content
    return response.json()["error"]


# --- the signature's rules ------------------------------------------------------------------


def test_a_drawn_signature_is_a_png_within_the_cap_and_a_typed_name_has_no_image():
    assert signing.decode_image("") == b""
    assert signing.decode_image(png_url()).startswith(b"\x89PNG")
    for bad in (
        "data:image/jpeg;base64,/9j/",
        "data:image/png;base64,@@@",
        "data:image/png;base64,aGVsbG8=",  # decodes, is no image
        png_url(size=(2500, 10)),  # longer than a signature pad
        "javascript:alert(1)",
        42,
    ):
        with pytest.raises(signing.InvalidSignature):
            signing.decode_image(bad)


def test_the_judge_signs_with_a_drawing_or_a_typed_name_and_signs_again_in_place(client):
    world = JudgedRun(client, status=RescueRun.Status.RUNNING)
    world.put(LOG)
    drawn = world.post("sign", {**JUDGE, "image": png_url()}).json()["signatures"]["judge"]
    assert drawn["typed"] is False and drawn["image_url"].startswith("data:image/png;base64,")
    typed = world.post("sign", JUDGE).json()["signatures"]["judge"]
    assert (typed["typed"], typed["image_url"]) == (True, None)
    assert RunSignature.objects.filter(run=world.run).count() == 1


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({**JUDGE, "name": " "}, "name_missing"),
        ({**JUDGE, "role": "team"}, "invalid"),
        ({**JUDGE, "image": "data:image/gif;base64,R0lGOD"}, "invalid_image"),
        ({**JUDGE, "agrees": True}, "invalid"),  # the judge does not answer for the team
        ({"role": "captain", "name": "C"}, "answer_missing"),
        ({**CAPTAIN, "agrees": False}, "comment_missing"),
        ({**CAPTAIN, "agrees": "no"}, "invalid"),
        ({"role": "captain", "name": "C", "cannot_sign_reason": "Hurt", "agrees": True}, "invalid"),
        (
            {"role": "captain", "name": "C", "cannot_sign_reason": "Hurt", "image": png_url()},
            "invalid",
        ),
    ],
)
def test_a_signature_that_breaks_the_rules_is_refused(client, body, code):
    world = JudgedRun(client, status=RescueRun.Status.RUNNING)
    world.put(LOG)
    assert error_of(world.post("sign", body)) == code
    assert not RunSignature.objects.filter(run=world.run).exists()


def test_the_captain_agrees_disagrees_with_a_comment_or_cannot_sign(client):
    world = JudgedRun(client, status=RescueRun.Status.RUNNING)
    world.put(LOG)
    disagree = {**CAPTAIN, "agrees": False, "comment": "We lost a point on the ramp."}
    row = world.post("sign", disagree).json()["signatures"]["captain"]
    assert (row["agrees"], row["comment"]) == (False, "We lost a point on the ramp.")
    cannot = world.post(
        "sign", {"role": "captain", "name": "Cap", "cannot_sign_reason": "Captain left"}
    ).json()["signatures"]["captain"]
    assert (cannot["agrees"], cannot["cannot_sign_reason"], cannot["comment"]) == (
        None,
        "Captain left",
        "",
    )
    # the first answer is withdrawn, not overwritten: signatures are never deleted
    old = RunSignature.every.get(run=world.run, role="captain", withdrawn_at__isnull=False)
    assert (old.agrees, old.comment) == (False, "We lost a point on the ramp.")


def test_the_audit_entry_of_a_signature_hides_the_free_text_and_keeps_the_name(client):
    world = JudgedRun(client, status=RescueRun.Status.RUNNING)
    world.put(LOG)
    world.post("sign", {**CAPTAIN, "agrees": False, "comment": "Private remark."})
    row = RunSignature.objects.get(run=world.run, role="captain")
    entry = LogEntry.objects.get_for_object(row).get(action=LogEntry.Action.CREATE)
    assert entry.changes["comment"] == ["None", REDACTED]
    assert entry.changes["name"][1] == CAPTAIN["name"]


def test_nobody_signs_a_run_that_has_not_started_or_is_locked(client):
    world = JudgedRun(client)  # pending: the team is not marked as here
    assert world.post("sign", JUDGE).status_code == 409
    world.run.status = RescueRun.Status.SIGNED
    world.run.save()
    assert world.post("sign", JUDGE).json()["error"] == "locked"


# --- submit ---------------------------------------------------------------------------------


def expected(run, log):
    """What the rules give the same log through ``build_values`` and ``evaluate``."""
    version = rule_set_for(run.stage).current_version()
    values = build_values(
        layout_model.effective(version.definition, version.layout),
        version.definition,
        map_model.load(run.map),
        log["inputs"],
        clock=log["clock"]["seconds"],
        controls=log["controls"],
        entry=False,
    )
    return evaluate(version.definition, values)


def test_submit_with_both_signatures_signs_and_locks_the_run_with_the_computed_score(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()
    answer = world.post("submit", {"log": LOG}).json()

    result = expected(world.run, LOG)
    run = world.refresh()
    assert answer["status"] == "signed" and run.status == RescueRun.Status.SIGNED
    assert (run.score, run.raw_score, run.time_seconds) == (result.score, result.raw_score, 120)
    assert answer["result"]["score"] == result.score and answer["result"]["breakdown"] == []
    assert run.rule_version == rule_set_for(world.stage).current_version()
    assert run.judge_log["submitted"]["by"]["id"] == world.judge.pk
    assert world.post("submit", {"log": LOG}).status_code == 409  # a second submit


def test_a_signed_runs_list_follows_a_new_tick_without_a_new_version_or_a_stale_run(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()
    world.post("submit", {"log": LOG})
    run = world.refresh()
    before = (run.score, run.rule_version, stale_count(world.stage))
    assert flow.result_of(run, run.judge_log)["breakdown"] == []  # no node ticked: no list

    rule_set = rule_set_for(world.stage)
    noted = run.judge_log["breakdown"][0]["node"]
    model.node(rule_set.definition, noted)[model.SHOW] = True
    rule_set.save()

    run = world.refresh()
    assert [r["node"] for r in flow.result_of(run, run.judge_log)["breakdown"]] == [noted]
    assert rule_set.current_version() == before[1]
    assert (run.score, run.rule_version, stale_count(world.stage)) == before
    assert expected(run, LOG).score == run.score


def test_a_captain_who_could_not_sign_leaves_the_run_scored_with_the_reason_and_still_locked(
    client,
):
    world = JudgedRun(client)
    world.started()
    world.post("sign", {**JUDGE, "image": png_url()})
    world.post("sign", {"role": "captain", "name": "Cap", "cannot_sign_reason": "Captain left"})
    assert world.post("submit", {"log": LOG}).json()["status"] == "scored"
    assert world.refresh().status == RescueRun.Status.SCORED
    assert world.put(LOG).json()["error"] == "locked"  # a Scored run with a submit is locked too


def test_a_team_that_does_not_agree_is_disputed(client):
    world = JudgedRun(client)
    world.started()
    world.post("sign", JUDGE)
    world.post("sign", {**CAPTAIN, "agrees": False, "comment": "A point is missing."})
    assert world.post("submit", {"log": LOG}).json()["status"] == "signed"
    assert signing.is_disputed(world.run) and signing.disputed_ids([world.run.pk]) == {world.run.pk}


@pytest.mark.parametrize("missing", ["judge", "captain"])
def test_submit_needs_both_signatures(client, missing):
    world = JudgedRun(client)
    world.started()
    world.sign_both()
    RunSignature.objects.filter(run=world.run, role=missing).delete()
    answer = world.post("submit", {"log": LOG})
    assert (answer.status_code, answer.json()["error"]) == (409, "signatures_missing")
    assert world.refresh().status == RescueRun.Status.RUNNING


def test_submit_is_refused_for_a_run_not_started_or_a_log_changed_after_the_captain_signed(client):
    world = JudgedRun(client)
    assert world.post("submit", {"log": LOG}).json()["error"] == "not_started"
    world.started()
    world.sign_both()
    changed = copy.deepcopy(LOG)
    changed["inputs"]["in_exit"] = False
    assert world.post("submit", {"log": changed}).json()["error"] == "captain_signed"
    assert world.post(
        "submit", {"log": {"v": 2, "inputs": {"in_stretches": {"cp:9": {}}}}}
    ).status_code in (400, 409)
    assert world.refresh().status == RescueRun.Status.RUNNING


def test_a_browser_log_carrying_the_servers_sections_changes_nothing_on_submit(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()
    forged = {**LOG, "submitted": {"by": "x"}, "reopened": [{"by": "x"}], "signatures": {"x": 1}}
    world.post("submit", {"log": forged})
    log = world.refresh().judge_log
    assert log["submitted"]["by"]["id"] == world.judge.pk and "reopened" not in log
    assert "signatures" not in log


def test_a_maze_run_scores_through_the_same_pages_as_build_values_and_evaluate(client):
    world = JudgedRun(client)
    stage = _run_stage(
        world.tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=world.stage.league
    )
    maze = RescueMapFactory(stage=stage, definition=maze_document(size=(2, 2, 1), placed=()))
    run = RescueRunFactory(stage=stage, map=maze, team=world.team)
    client.force_login(world.host)
    log = {**LOG, "clock": {"seconds": 75}, "inputs": {}}

    def call(method, name, body):
        return send(client, method, name, stage, run, body)

    assert call("post", "advance", {}).status_code == 200
    assert call("put", "draft", log).status_code == 200
    call("post", "sign", JUDGE)
    call("post", "sign", CAPTAIN)
    assert call("post", "submit", {"log": log}).status_code == 200

    run.refresh_from_db()
    result = expected(run, log)
    assert (run.status, run.score, run.raw_score, run.time_seconds) == (
        RescueRun.Status.SIGNED,
        result.score,
        result.raw_score,
        75,
    )


# --- the run time, signatures of a wiped result, the map picture's version ---------------------


def test_sign_and_submit_need_the_run_time_when_the_rules_read_the_clock(client):
    world = JudgedRun(client, status=RescueRun.Status.PENDING)
    world.started({**LOG, "clock": {}})
    assert world.post("sign", JUDGE).json()["error"] == "no_time"
    assert not RunSignature.objects.filter(run=world.run).exists()
    assert world.put(LOG).status_code == 200
    world.sign_both()
    answer = world.post("submit", {"log": {**LOG, "clock": {}}})
    assert answer.json()["error"] == "no_time"


def test_a_bulk_not_started_takes_the_signatures_so_the_run_can_be_judged_again(client):
    from rescue.run_writes import status_change

    world = JudgedRun(client, status=RescueRun.Status.PENDING)
    world.started()
    world.sign_both()
    assert RunSignature.objects.filter(run=world.run).count() == 2
    run = world.refresh()
    run.status = RescueRun.Status.SCORED  # signed -> bulk Scored keeps the signatures
    status_change(run, RescueRun.Status.PENDING)
    run.save()
    assert not RunSignature.objects.filter(run=run).exists()
    assert RunSignature.every.filter(run=run).count() == 2  # withdrawn, not deleted
    changed = {**LOG, "inputs": {**LOG["inputs"], "in_exit": False}}
    assert world.advance().status_code == 200
    # a page from before the reset is refused, on every way of writing
    assert world.put(changed).json()["error"] == "reset"
    assert world.post("sign", JUDGE).json()["error"] == "reset"
    assert world.post("submit", {"log": changed}).json()["error"] in ("reset", "signatures_missing")
    assert world.put({**changed, "generation": 1}).status_code == 200


def test_a_no_show_voids_the_signatures_without_deleting_them(client):
    from rescue.run_writes import set_no_show

    world = JudgedRun(client, status=RescueRun.Status.PENDING)
    world.started()
    world.sign_both()
    run = world.refresh()
    set_no_show(run)
    assert RunSignature.every.filter(run=run).count() == 2
    assert RunSignature.objects.filter(run=run).count() == 0


def test_taking_the_captains_signature_back_voids_it_logs_it_and_the_captain_signs_again(client):
    from django.db import IntegrityError, transaction

    world = JudgedRun(client)
    world.started()
    world.sign_both()
    answer = world.post("unsign_captain").json()
    assert answer["signatures"]["captain"] is None and answer["signatures"]["judge"]
    event = answer["draft"]["events"][-1]
    assert (event["seq"], event["label"]) == (2, "Captain's signature removed")
    assert saved(world.refresh())["events"][-1] == event
    assert world.post("unsign_captain").json()["error"] == "not_signed"
    # corrections are open again
    changed = {**LOG, "inputs": {"in_exit": False}, "events": answer["draft"]["events"]}
    assert world.put(changed).status_code == 200
    captain = RunSignature.Role.CAPTAIN
    taken = RunSignature.every.get(run=world.run, role=captain)
    assert taken.withdrawn_by == world.judge and "removed" in taken.withdrawn_reason
    assert RunSignature.every.filter(run=world.run, role=captain).count() == 1
    assert not RunSignature.objects.filter(run=world.run, role=captain).exists()
    world.post("sign", {"role": "captain", "name": "Cap Tain", "agrees": True})
    assert RunSignature.every.filter(run=world.run, role=captain).count() == 2
    assert RunSignature.objects.filter(run=world.run, role=captain).count() == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        RunSignature.objects.create(run=world.run, role=captain, signed_at=timezone.now())


@pytest.mark.parametrize(
    "rules", ["Rescue Line Entry 2026", "Rescue Line 2027"]
)  # no time / a Time
def test_a_hand_scored_run_keeps_its_score_through_review_signing_and_submit(client, rules):
    """The score staff typed stands: Submit neither scores the empty log nor asks for a run time."""
    world = JudgedRun(client, status=RescueRun.Status.SCORED, score=120, raw_score=120)
    use_rule_set(world.stage, rules)
    blank = {"v": 2}
    # checks confirmed, then a tap taken back with Undo: the containers it leaves are no entry
    checked = {"v": 2, "start": {"checks": {"name": "ok"}}, "controls": {"reached": {}}}
    checked["inputs"] = {"in_stretches": {"cp:1": {}}}
    assert world.put(checked).status_code == 200
    preview = world.post("preview", {"log": checked}).json()
    assert preview["score"] == 120 and "stored" not in preview
    world.sign_both()
    assert world.put(blank).status_code == 200  # Showed up is no change to sign again for
    assert world.post("submit", {"log": blank}).status_code == 200

    run = world.refresh()
    assert (run.status, run.score, run.raw_score) == (RescueRun.Status.SIGNED, 120, 120)
    assert [r.new for r in plan(run.stage, judged=True, include_signed=True)] == [None]


def test_the_preview_names_the_stored_score_a_scored_runs_draft_would_replace(client):
    world = JudgedRun(client, status=RescueRun.Status.SCORED, score=120)
    preview = world.post("preview", {"log": LOG}).json()
    assert preview["score"] != 120 and preview["stored"] == 120
