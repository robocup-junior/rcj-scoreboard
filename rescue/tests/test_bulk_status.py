"""The Runs page's bulk "Set status": the transition rules (``rescue.run_writes.plan_status``) and
what the page does with them; "Assign judge" and the other bulk actions refuse an empty post."""

import pytest
from django.contrib.messages import get_messages

from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.run_writes import (
    BULK_STATUS_CHOICES,
    NO_SHOW_LOG,
    plan_bulk_status,
    plan_status,
    status_change,
)
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import (
    _edit_version,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _runs_url,
    _staff,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

S = RescueRun.Status
SCORED_RESULT = {"score": 55, "raw_score": 55, "time_seconds": 90, "judge_log": {"tiles": {"1": 1}}}


def build_stage():
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    return stage, _runs_url(tournament, stage.league, stage), _staff(tournament, "rescue.committee")


world = module_world(build_stage)  # one stage for the module: every test adds its own runs


def _said(response):
    return " | ".join(str(m) for m in get_messages(response.wsgi_request))


def test_the_status_transition_rules(world):
    stage = world[0]

    def run(status, **kwargs):
        return RescueRunFactory(stage=stage, status=status, **kwargs)

    def scored(status=S.SCORED):
        return run(status, **SCORED_RESULT)

    # wiping a judged result is flagged and clears everything the judge wrote, nothing of staff's
    for source in (S.RUNNING, S.SCORED):
        judged = scored(source)
        judged.adjustment, judged.comment = -10, "re-run allowed"
        judged.save()
        assert plan_status(judged, S.PENDING) == (None, True), source
        status_change(judged, S.PENDING)
        judged.refresh_from_db()
        assert judged.status == S.PENDING
        assert (judged.score, judged.raw_score, judged.time_seconds, judged.judge_log) == (
            0,
            0,
            0,
            {"generation": 1},  # the wipe is counted: tablets drop their copy
        )
        assert (judged.adjustment, judged.comment) == (-10, "re-run allowed")  # staff's, kept
    assert plan_status(run(S.RUNNING), S.PENDING) == (None, False)  # no result: no warning

    # a no show goes back to not started with its marker dropped, and has no result to sign
    no_show = run(S.PENDING)
    status_change(no_show, S.NO_SHOW)
    no_show.refresh_from_db()
    assert (no_show.status, no_show.score, no_show.judge_log) == (S.NO_SHOW, 0, NO_SHOW_LOG)
    assert "no result" in plan_status(no_show, S.SCORED)[0]
    assert plan_status(no_show, S.PENDING) == (None, False)  # nothing judged is lost
    status_change(no_show, S.PENDING)
    no_show.refresh_from_db()
    assert (no_show.status, no_show.score, no_show.judge_log) == (S.PENDING, 0, {})

    # only a run not yet started becomes a no show
    assert plan_status(run(S.PENDING), S.NO_SHOW) == (None, False)
    for played in (S.RUNNING, S.SCORED, S.SIGNED):
        refusal, destroys = plan_status(scored(played), S.NO_SHOW)
        assert refusal and not destroys, played

    # scored and signed need a result; only a running or scored run is signed
    for target in (S.SCORED, S.SIGNED):
        refusal, _ = plan_status(run(S.RUNNING), target)
        assert refusal and "no result" in refusal, target
        assert plan_status(scored(S.RUNNING), target) == (None, False), target
    refusal, _ = plan_status(run(S.PENDING, **SCORED_RESULT), S.SIGNED)
    assert refusal and "Running or Scored" in refusal

    # a signed run only reopens as scored and keeps its result
    signed = scored(S.SIGNED)
    for target in (S.PENDING, S.RUNNING, S.NO_SHOW):
        refusal, destroys = plan_status(signed, target)
        assert refusal and "signed" in refusal and not destroys, target
    assert plan_status(signed, S.SCORED) == (None, False)
    status_change(signed, S.SCORED)
    signed.refresh_from_db()
    assert (signed.status, signed.score, signed.judge_log) == (
        S.SCORED,
        55,
        SCORED_RESULT["judge_log"],
    )

    # a run the judge submitted stays locked for the judge: only Reopen hands it back
    submitted = scored()
    submitted.judge_log = {"v": 2, "submitted": {"by": 1}}
    assert "Reopen" in plan_status(submitted, S.RUNNING)[0]

    # reopening a scored run as running keeps the result; a run already there is left alone
    reopened = scored()
    assert plan_status(reopened, S.RUNNING) == (None, False)
    status_change(reopened, S.RUNNING)
    reopened.refresh_from_db()
    assert (reopened.status, reopened.score) == (S.RUNNING, 55)
    assert plan_status(run(S.PENDING), S.PENDING)[0] == "already not started"

    # the bulk bar offers only not started, no show and scored (of a signed run)
    assert [value for value, _ in BULK_STATUS_CHOICES] == [S.PENDING, S.NO_SHOW, S.SCORED]
    for target in (S.RUNNING, S.SIGNED):
        assert "judge screen" in plan_bulk_status(run(S.PENDING), target)[0]
    assert "signed run" in plan_bulk_status(scored(), S.SCORED)[0]
    assert plan_bulk_status(scored(S.SIGNED), S.SCORED) == (None, False)
    assert plan_bulk_status(scored(), S.PENDING) == (None, True)


def test_set_status_moves_what_may_move_names_the_rest_and_refuses_what_it_cannot(client, world):
    stage, url, user = world
    client.force_login(user)
    scored = RescueRunFactory(stage=stage, status=S.SCORED, **SCORED_RESULT)
    no_show = RescueRunFactory(stage=stage, status=S.NO_SHOW)
    signed = RescueRunFactory(stage=stage, status=S.SIGNED, score=70)

    response = client.post(
        url,
        {
            "action": "set_status",
            "status": "pending",
            "run_id": [scored.pk, no_show.pk, signed.pk],
        },
    )

    scored.refresh_from_db(), no_show.refresh_from_db(), signed.refresh_from_db()
    assert (scored.status, scored.score, scored.judge_log) == (S.PENDING, 0, {"generation": 1})
    assert (no_show.status, no_show.judge_log) == (S.PENDING, {})
    assert (signed.status, signed.score) == (S.SIGNED, 70)
    said = _said(response)
    assert "2 runs set to Not started" in said and "Left 1 run(s) as they are" in said
    assert "signed off" in said

    # "scored" reopens only signed runs
    pending = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(
        url, {"action": "set_status", "status": "scored", "run_id": [signed.pk, pending.pk]}
    )
    signed.refresh_from_db(), pending.refresh_from_db()
    assert (signed.status, signed.score) == (S.SCORED, 70)
    assert pending.status == S.PENDING
    assert "1 run set to Scored" in _said(response) and "only a signed run" in _said(response)

    # never the statuses of the judge screen, nor a missing or unknown one
    for post in (
        {"status": "running"},
        {"status": "signed"},
        {"status": "cancelled"},
        {},
        {"status": ""},
        {"status": "nonsense"},
    ):
        response = client.post(url, {"action": "set_status", "run_id": [pending.pk], **post})
        pending.refresh_from_db()
        assert pending.status == S.PENDING, post
        assert "Pick the status to set" in _said(response), post

    # a run changed since the list was shown is skipped
    response = client.post(
        url,
        {
            "action": "set_status",
            "status": "no_show",
            "run_id": [pending.pk],
            f"version_{pending.pk}": pending.version + 1,
        },
    )
    pending.refresh_from_db()
    assert pending.status == S.PENDING
    assert response.status_code == 409
    assert response.context["refused"]
    assert response.context["draft"] == f"Status: {S.NO_SHOW.label}"

    # no run ticked: refused for every bulk action; assigning a judge needs a pick
    for action in ("set_status", "assign_judge", "delete"):
        response = client.post(url, {"action": action, "status": "no_show", "judge": ""})
        assert RescueRun.objects.filter(pk=pending.pk, status=S.PENDING).exists(), action
        assert "Tick at least one run first" in _said(response), action
    response = client.post(url, {"action": "assign_judge", "run_id": [pending.pk]})
    assert "Pick a judge" in _said(response)
    response = client.post(url, {"action": "assign_judge", "run_id": [pending.pk], "judge": ""})
    assert "Nobody judges 1 run now" in _said(response)


@pytest.mark.sweep
def test_the_bulk_bar_starts_hidden_and_nothing_is_ticked_in_the_judge_list(client, world):
    """Left to itself the judge list ticks its "Nobody yet" row, and an untouched bar would unassign."""
    stage, url, user = world
    client.force_login(user)
    RescueRunFactory(stage=stage, status=S.SCORED, **SCORED_RESULT)
    page = client.get(url).content.decode()
    assert (
        'data-bulk-bar="run_id"' in page
        and "hidden>" in page.split('data-bulk-bar="run_id"')[1][:300]
    )
    assert 'data-wipes="pending"' in page  # each row names the statuses that wipe it
    judge = page.split('id="bulk-judge"')[1].split('id="bulk-status"')[0]
    assert 'type="radio"' in judge and "checked" not in judge


@pytest.mark.sweep
def test_the_run_edit_page_follows_the_same_rules(client, world):
    stage, _url, user = world
    tournament = stage.league.tournament
    client.force_login(user)

    def edit(run, **changes):
        """Post the run's edit form with ``changes`` as staff would; the run is re-read."""
        version = _edit_version(client, tournament, stage, run)
        url = _run_edit_url(tournament, stage.league, stage, run)
        response = client.post(url, _run_edit_data(run, version, **changes))
        run.refresh_from_db()
        return response

    signed = RescueRunFactory(stage=stage, status=S.SIGNED, **SCORED_RESULT)
    response = edit(signed, status="pending", score=0, time_seconds=0)
    assert response.status_code == 400 and signed.status == S.SIGNED
    assert signed.score == 55 and "signed off" in response.content.decode().lower()

    # a wrong No show corrected to a real run of 0 points: the typed time is its result
    no_show = RescueRunFactory(
        stage=stage, status=S.NO_SHOW, time_seconds=480, judge_log={"no_show": True}
    )
    assert edit(no_show, status="scored", time_seconds=300).status_code == 302
    assert (no_show.status, no_show.score, no_show.time_seconds) == (S.SCORED, 0, 300)
    assert no_show.judge_log == {}

    # clearing the score in the form wipes what the form does not show
    run = RescueRunFactory(stage=stage, status=S.SCORED, **SCORED_RESULT)
    assert edit(run, status="pending", score=0, time_seconds=0).status_code == 302
    assert (run.status, run.score, run.raw_score, run.time_seconds, run.judge_log) == (
        S.PENDING,
        0,
        0,
        0,
        {"generation": 1},
    )
