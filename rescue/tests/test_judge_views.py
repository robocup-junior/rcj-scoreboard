"""The judge pages' server side: who may open them, the run bundle, the draft, the server's score,
Advance and No show. Submit, signing and reopen have their own files."""

import pytest
from django.urls import reverse

from inspection.tests.factories import LeagueInspectionFactory, PhotoFactory, RobotFactory
from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.judge import flow, schedule, screen
from rescue.judge.models import RunSignature
from rescue.models import RescueRun, RunNoteReview
from rescue.rules.rescore import plan
from rescue.rules.service import time_limit
from rescue.run_writes import bare_log
from rescue.tests.factories import RescueRunFactory
from rescue.tests.judge_views_helpers import LOG, JudgedRun, judge_url, saved, send
from rescue.tests.views_helpers import _run_stage, _simulation_run, _staff

pytestmark = pytest.mark.django_db

PENDING, RUNNING, NO_SHOW = (
    RescueRun.Status.PENDING,
    RescueRun.Status.RUNNING,
    RescueRun.Status.NO_SHOW,
)


# --- who and what ---------------------------------------------------------------------------


def test_a_simulation_run_has_no_such_page_and_a_run_without_a_map_gets_the_explanation(client):
    world = JudgedRun(client)
    stage = _run_stage(
        world.tournament, stage_type=RESCUE_STAGE_TYPE_SIMULATION, league=world.stage.league
    )
    client.force_login(world.host)
    assert client.get(judge_url("start", stage, _simulation_run(stage))).status_code == 404

    world.run.map = None
    world.run.save()
    page = client.get(judge_url("scoring", world.stage, world.run))
    assert page.status_code == 200 and b"no map yet" in page.content


def test_only_the_seated_judge_and_result_staff_open_a_run(client):
    world = JudgedRun(client)
    assert client.get(judge_url("start", world.stage, world.run)).status_code == 200
    client.force_login(_staff(world.tournament, "rescue.judge"))  # a judge, but not of this run
    assert client.get(judge_url("start", world.stage, world.run)).status_code == 403
    assert send(client, "put", "draft", world.stage, world.run, LOG).status_code == 403


# --- the bundle -----------------------------------------------------------------------------


def test_the_bundle_carries_the_run_its_photos_the_gate_and_the_endpoints(
    client, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    world = JudgedRun(client)
    PhotoFactory(robot=None, team=world.team)
    PhotoFactory(robot=RobotFactory(team=world.team, number=1))
    earlier = RescueRunFactory(
        stage=world.stage,
        team=world.team,
        status=RescueRun.Status.SCORED,
        comment="Lost a wheel.",
    )
    RunNoteReview.objects.create(
        run=earlier, team=world.team, reviewed_comment=earlier.comment, note="Check the wheels."
    )
    LeagueInspectionFactory(
        league=world.stage.league, mode="every_game", robots_per_team=1, on_missing="block"
    )

    page = client.get(judge_url("start", world.stage, world.run))
    bundle = page.context["bundle"]
    run = bundle["run"]

    assert bundle["page"] == "start" and bundle["league"] == "line"
    assert (run["team_name"], run["status"], run["locked"], run["disputed"]) == (
        "Rolling Stones",
        "pending",
        False,
        False,
    )
    assert run["inspection"]["state"] == "missing" and run["inspection"]["blocked"] is True
    assert "cannot play" in run["inspection"]["message"]
    assert run["signatures"] == {"judge": None, "captain": None}
    assert run["draft"]["v"] == 2 and run["result"] is None
    assert run["notes"] == ["Check the wheels."]
    assert run["urls"]["draft"] == judge_url("draft", world.stage, world.run)
    assert run["urls"]["schedule"] == reverse("tournament:my_matches", args=[world.tournament.slug])
    assert run["urls"]["run_page"] is None  # a judge without the Runs page gets no link to it
    for kind in ("team_photo", "robot_photo"):
        photo = client.get(run[kind])  # served to a judge, who may not inspect
        assert photo.status_code == 200 and b"".join(photo.streaming_content).startswith(b"\x89PNG")


def test_a_team_without_photos_and_a_league_without_inspection(client):
    world = JudgedRun(client)
    run = client.get(judge_url("start", world.stage, world.run)).context["bundle"]["run"]
    assert (run["team_photo"], run["robot_photo"]) == (None, None)
    assert run["inspection"] == {"state": "none", "message": "", "blocked": False, "url": None}
    assert client.get(judge_url("team_photo", world.stage, world.run)).status_code == 404


def test_the_map_png_is_cached_per_map_version(client):
    world = JudgedRun(client)
    url = judge_url("map_png", world.stage, world.run)
    first = client.get(url)
    assert first["Content-Type"] == "image/png" and "attachment" not in first.get(
        "Content-Disposition", ""
    )
    assert client.get(url, HTTP_IF_NONE_MATCH=first["ETag"]).status_code == 304
    assert client.get(url, {"floor": 5}).status_code == 404


# --- the draft ------------------------------------------------------------------------------


def test_a_draft_is_stored_without_scoring_and_one_that_lacks_stored_events_is_refused(client):
    world = JudgedRun(client, status=RUNNING)
    later = {**LOG, "events": [*LOG["events"], {"seq": 2, "label": "Exit bonus"}], "inputs": {}}

    assert world.put(LOG).json()["seq"] == 1
    version = world.refresh().version
    assert world.put(LOG).json()["seq"] == 1  # a repeat
    assert world.refresh().version == version
    assert world.put(later).json()["seq"] == 2
    assert world.refresh().version == version  # staff can still save the run being judged
    stored = world.refresh().judge_log
    other = {**LOG, "events": [*LOG["events"], {"seq": 2, "label": "Other tablet"}]}
    ahead = {**other, "events": [*other["events"], {"seq": 3, "label": "And on"}]}
    for late in (LOG, other, ahead):  # behind, level and ahead of the stored number
        refused = world.put(late)
        assert (refused.status_code, refused.json()["error"]) == (409, "moved")
    assert world.refresh().judge_log == stored
    assert (world.run.score, world.run.status) == (0, RUNNING)


def test_a_run_not_started_takes_the_start_page_but_no_entries(client):
    """A tablet left open on Scoring must not undo a staff reset."""
    world = JudgedRun(client)
    refused = world.put(LOG)
    assert (refused.status_code, refused.json()["error"]) == (409, "not_started")
    for page in ("scoring", "review"):
        answer = client.get(judge_url(page, world.stage, world.run))
        assert answer.url == judge_url("start", world.stage, world.run)
    start = {"v": 2, "start": LOG["start"], "clock": {"started_ms": 1_700_000_000_000}}
    assert world.put(start).status_code == 200


def test_a_draft_never_takes_the_servers_sections_from_the_browser(client):
    world = JudgedRun(client)
    world.started()
    world.put(
        {**LOG, "submitted": {"by": "me"}, "reopened": [{"x": 1}], "start": {"advanced": False}}
    )
    log = saved(world.refresh())
    assert "submitted" not in log and "reopened" not in log
    assert log["start"]["advanced"] is True  # Advance's mark stays


def test_a_draft_keeps_what_the_scorer_wrote(client):
    world = JudgedRun(client, status=RUNNING, score=40)
    world.run.judge_log = {**LOG, "breakdown": [{"label": "x"}], "earned": {"score": 40}}
    world.run.save()
    world.put({**LOG, "clock": {"seconds": 99}})
    run = world.refresh()
    assert run.judge_log["breakdown"] and run.judge_log["clock"] == {"seconds": 99}
    assert run.score == 40


@pytest.mark.parametrize("status", [RescueRun.Status.SIGNED, NO_SHOW])
def test_a_locked_run_refuses_a_draft(client, status):
    world = JudgedRun(client, status=status)
    response = world.put(LOG)
    assert (response.status_code, response.json()["error"]) == (409, "locked")
    assert world.refresh().judge_log in ({}, {"no_show": True})


def test_a_draft_must_be_a_log_v2_in_a_json_object(client):
    world = JudgedRun(client)
    assert world.put({"v": 1}).status_code == 400
    assert send(client, "put", "draft", world.stage, world.run, raw=b"[1]").status_code == 400
    assert (
        send(client, "put", "draft", world.stage, world.run, raw=b'{"v": NaN}').status_code == 400
    )
    assert (
        send(client, "put", "draft", world.stage, world.run, raw=b"nope").json()["error"]
        == "invalid"
    )


def test_corrections_stop_once_the_captain_signed_but_events_still_pass(client):
    world = JudgedRun(client)
    world.started()
    world.sign_both()

    refused = world.put({**LOG, "inputs": {"in_exit": False}})
    assert (refused.status_code, refused.json()["error"]) == (409, "captain_signed")
    assert saved(world.refresh())["inputs"] == LOG["inputs"]
    event = {"seq": 2, "label": "Looked at the score"}
    assert world.put({**LOG, "events": [*LOG["events"], event]}).status_code == 200


# --- preview --------------------------------------------------------------------------------


def test_the_preview_scores_the_log_and_stores_nothing(client):
    world = JudgedRun(client, status=RUNNING)
    answer = world.post("preview", {"log": LOG}).json()
    assert answer["time_seconds"] == 120 and answer["breakdown"]
    assert world.refresh().judge_log == {} and world.run.score == 0
    # a run scored by hand or on an older page keeps its number until the judge enters something
    world.run.status, world.run.score = RescueRun.Status.SCORED, 120
    world.run.save()
    untouched = {"v": 2, "start": {"checks": {}}, "clock": {}, "inputs": {}, "controls": {}}
    assert world.post("preview", {"log": untouched}).json()["score"] == 120
    assert world.post("preview", {"log": LOG}).json()["score"] != 120
    assert (
        world.post(
            "preview", {"log": {"v": 2, "inputs": {"in_stretches": {"cp:9": {"lop": 1}}}}}
        ).status_code
        == 400
    )
    assert world.post("preview", {"log": "x"}).status_code == 400


@pytest.mark.parametrize(
    "clock", [{}, {"started_ms": 1_700_000_000_000}], ids=["no clock", "clock started"]
)
def test_nothing_scores_before_the_judge_advances(client, clock):
    world = JudgedRun(client, status=PENDING)
    answer = world.post("preview", {"log": {**LOG, "clock": clock}}).json()
    assert (answer["score"], answer["raw_score"], answer["breakdown"]) == (0, 0, [])


# --- advance --------------------------------------------------------------------------------


def test_advance_makes_the_run_running_and_counted_as_showed_up(client):
    world = JudgedRun(client)
    world.put(LOG)
    answer = world.advance().json()
    assert answer["next"] == judge_url("scoring", world.stage, world.run)
    run = world.refresh()
    assert run.status == RUNNING and saved(run)["start"]["advanced"] is True
    assert world.advance().status_code == 200  # a second press changes nothing


def test_advance_sets_the_flow_input_of_the_line_entry_rules(client, monkeypatch):
    world = JudgedRun(client)
    monkeypatch.setattr("rescue.judge.api.bundle.flow_inputs", lambda stage: ["in_showed_up"])
    world.advance()
    assert saved(world.refresh())["inputs"]["in_showed_up"] is True


def test_advance_is_refused_with_a_check_that_is_not_correct(client):
    world = JudgedRun(client)
    world.put({"v": 2, "start": {"checks": {"name": "ok", "team": "ok", "robot": "bad"}}})
    answer = world.advance()
    assert (answer.status_code, answer.json()["error"]) == (409, "check")
    assert "robot photo" in answer.json()["message"]
    assert world.refresh().status == PENDING


def test_advance_is_refused_while_the_inspection_gate_blocks_even_for_result_staff(client):
    world = JudgedRun(client)
    LeagueInspectionFactory(
        league=world.stage.league, mode="every_game", robots_per_team=1, on_missing="block"
    )
    client.force_login(world.host)
    answer = world.advance()
    assert (answer.status_code, answer.json()["error"]) == (409, "inspection")
    assert world.refresh().status == PENDING


# --- no show --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,clock",
    [
        (PENDING, {}),
        (PENDING, {"started_ms": 1}),  # marked long after the limit ran out
        (RUNNING, {"seconds": 99}),
    ],
)
def test_no_show_takes_the_whole_run_time_scores_zero_and_locks(client, status, clock):
    world = JudgedRun(client, status=status)
    world.put({**LOG, "clock": clock})
    assert world.post("no_show").json()["next"]
    run = world.refresh()
    assert (run.status, run.score, run.raw_score, bare_log(run.judge_log)) == (
        NO_SHOW,
        0,
        0,
        {"no_show": True},
    )
    assert run.time_seconds == time_limit(world.stage.pk) > 0
    assert world.put(LOG).status_code == 409
    # the locked run's Review shows the stored 0, not what the rules give a blank log
    page = client.get(judge_url("review", world.stage, run))
    assert page["Cache-Control"] == "no-store"
    assert page.context["bundle"]["run"]["result"]["score"] == 0
    [kept] = plan(world.stage, judged=True)  # a re-score leaves it at 0 and the limit
    assert kept.new is None


@pytest.mark.parametrize("status", [RescueRun.Status.SCORED, RescueRun.Status.SIGNED, NO_SHOW])
def test_no_show_is_refused_once_the_run_is_scored_or_locked(client, status):
    world = JudgedRun(client, status=status, score=40, time_seconds=90)
    assert world.post("no_show").status_code == 409
    assert (world.refresh().status, world.run.score) == (status, 40)


def test_the_last_event_number_is_the_highest_even_out_of_order():
    assert flow.last_seq({"events": [{"seq": 3}, {"seq": 1}, {"seq": True}, {}, {"seq": "9"}]}) == 3


def test_a_draft_from_a_tablet_that_never_saw_advance_keeps_what_advance_counted(client):
    world = JudgedRun(client)
    run = world.run
    run.judge_log = {"v": 2, "start": {"advanced": True}, "inputs": {"in_showed": True}}
    run.status = RUNNING
    run.save()
    flow.save_draft(run, {"v": 2, "inputs": {}}, ["in_showed"])
    assert saved(world.refresh())["inputs"]["in_showed"] is True


def test_what_advance_counted_is_no_change_to_the_scores_for_the_captains_signature(client):
    world = JudgedRun(client)
    run = world.run
    run.judge_log = {"v": 2, "start": {"advanced": True}, "inputs": {"in_showed": True}}
    run.status = RUNNING
    run.save()
    tablet = flow.flow_log(run, {"v": 2, "inputs": {}}, ["in_showed"])
    assert not flow.changes_scores(flow.current(run), tablet)


def test_a_scored_run_never_advanced_counts_what_advance_counts_in_draft_and_preview(client):
    world = JudgedRun(client)
    run = world.run
    run.judge_log = {"v": 2, "inputs": {"in_showed": True}}
    run.status = RescueRun.Status.SCORED
    run.save()
    tablet = flow.flow_log(run, {"v": 2, "inputs": {}}, ["in_showed"])
    assert tablet["inputs"] == {"in_showed": True}


def test_a_photo_check_left_not_correct_no_longer_stops_advance_once_its_tile_is_gone(client):
    world = JudgedRun(client)
    world.put({"v": 2, "start": {"checks": {"name": "ok", "team": "ok", "robot": "bad"}}})
    row = screen.for_stage(world.stage)
    for arr in row.layout["layouts"]["start"].values():
        arr[:] = [t for t in arr if t["ref"] != "f:st_robot_photo"]
    row.save()
    assert world.advance().status_code == 200


def test_advance_reads_a_screen_stored_in_an_older_format(client):
    world = JudgedRun(client)
    row = screen.for_stage(world.stage)
    row.layout = {"format": "rcj-judge-screen", "version": 1, "pages": {}}
    row.save()
    assert world.advance().status_code == 200


def test_entries_the_map_no_longer_has_are_dropped_when_a_judge_page_opens(client):
    """Staff can change the map of a run being judged; every score of the old draft is refused."""
    world = JudgedRun(client, status=RUNNING)
    stale = {**LOG, "inputs": {"in_stretches": {"cp:1": {"lop": 1}, "cp:9": {"lop": 2}}}}
    assert world.put(stale).status_code == 200
    world.sign_both()
    assert world.post("preview", {"log": stale}).json()["error"] == "invalid_log"

    page = client.get(judge_url("scoring", world.stage, world.run))

    log = saved(world.refresh())
    assert log["inputs"] == {"in_stretches": {"cp:1": {"lop": 1}}}
    assert log["events"][-1]["server"] and "removed" in str(list(page.context["messages"]))
    assert not RunSignature.objects.filter(run=world.run, role="captain").exists()
    assert world.post("preview", {"log": log}).status_code == 200


def test_a_run_staff_set_to_running_continues_at_start_until_it_is_advanced(client):
    """Only Advance counts what the rules give a team for showing up."""
    world = JudgedRun(client, status=RUNNING)
    assert schedule._row(world.run, False, False).url == judge_url("start", world.stage, world.run)
    world.advance()
    assert schedule._row(world.refresh(), False, False).url == judge_url(
        "scoring", world.stage, world.run
    )
