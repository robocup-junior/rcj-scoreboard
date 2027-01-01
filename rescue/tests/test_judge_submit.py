"""Signing and Submit on the judge pages: the signatures' rules, the lock, and the score the new
path stores."""

import copy
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.activity.audit import REDACTED
from core.rule_graph import model
from core.rule_graph.evaluate import evaluate
from core.setup.tournament_export import write_export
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


def test_the_signatures_and_their_rules(client):
    """Who may sign when, drawn or typed, the captain's three answers and the audit entry."""
    world = JudgedRun(client)  # pending: the team is not marked as here
    assert world.post("sign", JUDGE).status_code == 409
    world.run.status = RescueRun.Status.SIGNED
    world.run.save()
    assert world.post("sign", JUDGE).json()["error"] == "locked"

    world.run.status = RescueRun.Status.RUNNING
    world.run.save()
    world.put(LOG)
    for body, code in BAD_SIGNATURES:
        assert error_of(world.post("sign", body)) == code, body
    assert not RunSignature.objects.filter(run=world.run).exists()

    drawn = world.post("sign", {**JUDGE, "image": png_url()}).json()["signatures"]["judge"]
    assert drawn["typed"] is False and drawn["image_url"].startswith("data:image/png;base64,")
    typed = world.post("sign", JUDGE).json()["signatures"]["judge"]
    assert (typed["typed"], typed["image_url"]) == (True, None)
    assert RunSignature.objects.filter(run=world.run).count() == 1

    world.post("sign", {**CAPTAIN, **world.seen(), "agrees": False, "comment": "Private remark."})
    row = RunSignature.objects.get(run=world.run, role="captain")
    entry = LogEntry.objects.get_for_object(row).get(action=LogEntry.Action.CREATE)
    assert entry.changes["comment"] == ["None", REDACTED]
    assert entry.changes["name"][1] == CAPTAIN["name"]

    disagree = {
        **CAPTAIN,
        **world.seen(),
        "agrees": False,
        "comment": "We lost a point on the ramp.",
    }
    row = world.post("sign", disagree).json()["signatures"]["captain"]
    assert (row["agrees"], row["comment"]) == (False, "We lost a point on the ramp.")
    cannot = world.post(
        "sign",
        {"role": "captain", "name": "Cap", "cannot_sign_reason": "Captain left", **world.seen()},
    ).json()["signatures"]["captain"]
    assert (cannot["agrees"], cannot["cannot_sign_reason"], cannot["comment"]) == (
        None,
        "Captain left",
        "",
    )
    # the first answer is withdrawn, not overwritten: signatures are never deleted
    old = RunSignature.every.get(
        run=world.run, comment="We lost a point on the ramp.", withdrawn_at__isnull=False
    )
    assert (old.agrees, old.comment) == (False, "We lost a point on the ramp.")


#: Signatures that break a rule, with the error each gets.
BAD_SIGNATURES = [
    ({**JUDGE, "name": " "}, "name_missing"),
    ({**JUDGE, "role": "team"}, "invalid"),
    ({**JUDGE, "agrees": True}, "invalid"),  # the judge does not answer for the team
    ({"role": "captain", "name": "C"}, "answer_missing"),
    ({**CAPTAIN, "agrees": False}, "comment_missing"),
    ({**CAPTAIN, "agrees": "no"}, "invalid"),
    ({"role": "captain", "name": "C", "cannot_sign_reason": "Hurt", "agrees": True}, "invalid"),
    (
        {"role": "captain", "name": "C", "cannot_sign_reason": "Hurt", "image": png_url()},
        "invalid",
    ),
]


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


def test_submit_needs_both_signatures_then_locks_the_run_with_the_computed_score(client):
    """Refused without a start, a run time or a signature; the server's sections are its own."""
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

    RunSignature.every.filter(run=world.run).delete()
    assert world.put({**LOG, "clock": {}}).status_code == 200
    assert world.post("sign", JUDGE).json()["error"] == "no_time"
    assert not RunSignature.objects.filter(run=world.run).exists()
    assert world.put(LOG).status_code == 200
    world.sign_both()
    answer = world.post("submit", {"log": {**LOG, "clock": {}}})
    assert answer.json()["error"] == "no_time"

    for missing in ("judge", "captain"):
        world.sign_both()
        RunSignature.objects.filter(run=world.run, role=missing).delete()
        answer = world.post("submit", {"log": LOG})
        assert (answer.status_code, answer.json()["error"]) == (409, "signatures_missing")
        assert world.refresh().status == RescueRun.Status.RUNNING

    forged = {**LOG, "submitted": {"by": "x"}, "reopened": [{"by": "x"}], "signatures": {"x": 1}}
    world.sign_both()
    answer = world.post("submit", {"log": forged}).json()

    log = world.refresh().judge_log
    assert "reopened" not in log and "signatures" not in log
    result = expected(world.run, LOG)
    run = world.refresh()
    assert answer["status"] == "signed" and run.status == RescueRun.Status.SIGNED
    assert (run.score, run.raw_score, run.time_seconds) == (result.score, result.raw_score, 120)
    assert answer["result"]["score"] == result.score and answer["result"]["breakdown"] == []
    assert run.rule_version == rule_set_for(world.stage).current_version()
    assert run.judge_log["submitted"]["by"]["id"] == world.judge.pk
    assert world.post("submit", {"log": LOG}).status_code == 409  # a second submit


def test_a_tick_keeps_the_captains_signature_and_changes_only_the_list_of_a_signed_run(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()
    result = expected(world.refresh(), LOG)
    rule_set = rule_set_for(world.stage)
    version = rule_set.current_version()
    noted = result.breakdown[0]["node"]
    model.node(rule_set.definition, noted)[model.SHOW] = True  # between Sign and Submit
    rule_set.save()

    answer = world.post("submit", {"log": LOG}).json()
    assert answer["status"] == "signed"
    assert [r["node"] for r in answer["result"]["breakdown"]] == [noted]
    run = world.refresh()
    assert (run.score, run.rule_version, stale_count(world.stage)) == (result.score, version, 0)

    del model.node(rule_set.definition, noted)[model.SHOW]
    rule_set.save()
    run = world.refresh()
    assert flow.result_of(run, run.judge_log)["breakdown"] == []
    assert (run.score, rule_set.current_version()) == (result.score, version)


def test_the_captain_signs_only_the_score_the_server_has_and_submit_stores_no_other(client):
    world = JudgedRun(client)
    world.started()
    world.post("sign", JUDGE)
    read = world.seen()
    corrected = {**LOG, "inputs": {"in_exit": False}}  # from a second tablet
    assert world.put(corrected).status_code == 200
    assert world.post("sign", {**CAPTAIN, **read}).json()["error"] == "score_changed"
    assert (
        world.post("sign", CAPTAIN).json()["error"] == "score_changed"
    )  # says nothing of what it saw

    later = {**LOG, "events": [*LOG["events"], {"seq": 2, "label": "Another tablet"}]}
    assert world.put(later).status_code == 200  # entries this page has not seen, same score
    behind = {**CAPTAIN, **world.seen(), "last": LOG["events"][-1]}
    assert world.post("sign", behind).json()["error"] == "moved"

    assert world.post("sign", {**CAPTAIN, **world.seen()}).status_code == 200
    rules = rule_set_for(world.stage)  # the exit bonus is edited before Submit
    for node in rules.definition["nodes"]:
        if node["id"] == "b_exit.constant":
            node["settings"]["value"] = "90"
    rules.save()
    assert world.seen()["score"] != read["score"]
    assert world.post("submit", {"log": later}).json()["error"] == "score_changed"
    assert world.refresh().status == RescueRun.Status.RUNNING


def test_the_tournament_export_holds_the_captains_answer_and_no_signature(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()  # withdrawn by the next answer
    world.sign_both(agrees=False, comment="A point is missing.", image=png_url())
    file = BytesIO()
    write_export(file, world.tournament)
    with ZipFile(file) as archive:
        rows = json.loads(archive.read("tournament.json"))
    [row] = [r["fields"] for r in rows if r["model"] == "rescue.RunSignature"]
    assert row == {"run": world.run.pk, "agrees": False, "comment": "A point is missing."}


def test_a_captain_who_could_not_sign_leaves_the_run_scored_with_the_reason_and_still_locked(
    client,
):
    world = JudgedRun(client)
    world.started()
    world.post("sign", {**JUDGE, "image": png_url()})
    cannot = {"role": "captain", "name": "Cap", "cannot_sign_reason": "Captain left"}
    world.post("sign", {**cannot, **world.seen()})
    assert world.post("submit", {"log": LOG}).json()["status"] == "scored"
    assert world.refresh().status == RescueRun.Status.SCORED
    assert world.put(LOG).json()["error"] == "locked"  # a Scored run with a submit is locked too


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
    last = {"last": log["events"][-1]}
    call("post", "sign", {**JUDGE, **last})
    shown = call("post", "preview", {"log": log}).json()
    read = {k: shown[k] for k in ("score", "time_seconds")}
    call("post", "sign", {**CAPTAIN, **last, **read})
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


def test_a_bulk_not_started_or_a_no_show_voids_the_signatures_without_deleting_them(client):
    """So the run can be judged again, and a page from before the reset is refused."""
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

    world.sign_both()
    before = RunSignature.every.filter(run=run).count()
    from rescue.run_writes import set_no_show

    run = world.refresh()
    set_no_show(run)
    assert RunSignature.every.filter(run=run).count() == before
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
    world.post("sign", {"role": "captain", "name": "Cap Tain", "agrees": True, **world.seen()})
    assert RunSignature.every.filter(run=world.run, role=captain).count() == 2
    assert RunSignature.objects.filter(run=world.run, role=captain).count() == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        RunSignature.objects.create(run=world.run, role=captain, signed_at=timezone.now())


@pytest.mark.parametrize(
    "rules",  # no time / a Time
    [pytest.param("Rescue Line Entry 2026", marks=pytest.mark.sweep), "Rescue Line 2027"],
)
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
