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

pytestmark = pytest.mark.django_db

S = RescueRun.Status
SCORED_RESULT = {"score": 55, "raw_score": 55, "time_seconds": 90, "judge_log": {"tiles": {"1": 1}}}


def _run(status, **kwargs):
    return RescueRunFactory(stage=_run_stage(), status=status, **kwargs)


def _scored(status=S.SCORED):
    return _run(status, **SCORED_RESULT)


@pytest.mark.parametrize("source", [S.RUNNING, S.SCORED])
def test_wiping_a_judged_result_is_flagged_and_clears_everything_the_judge_wrote(source):
    run = _scored(source)
    run.adjustment, run.comment = -10, "re-run allowed"
    run.save()
    assert plan_status(run, S.PENDING) == (None, True)

    status_change(run, S.PENDING)
    run.refresh_from_db()

    assert run.status == S.PENDING
    assert (run.score, run.raw_score, run.time_seconds, run.judge_log) == (0, 0, 0, {})
    assert (run.adjustment, run.comment) == (-10, "re-run allowed")  # staff's, kept


def test_a_running_run_without_a_result_moves_back_without_a_warning():
    run = _run(S.RUNNING)
    assert plan_status(run, S.PENDING) == (None, False)


def test_a_no_show_goes_back_to_not_started_with_its_marker_dropped():
    run = _run(S.PENDING)
    status_change(run, S.NO_SHOW)
    run.refresh_from_db()
    assert (run.status, run.score, run.judge_log) == (S.NO_SHOW, 0, NO_SHOW_LOG)

    assert plan_status(run, S.PENDING) == (None, False)  # nothing judged is lost
    status_change(run, S.PENDING)
    run.refresh_from_db()
    assert (run.status, run.score, run.judge_log) == (S.PENDING, 0, {})


def test_only_a_run_not_yet_started_becomes_a_no_show():
    assert plan_status(_run(S.PENDING), S.NO_SHOW) == (None, False)
    for played in (S.RUNNING, S.SCORED, S.SIGNED):
        refusal, destroys = plan_status(_scored(played), S.NO_SHOW)
        assert refusal and not destroys


@pytest.mark.parametrize("target", [S.SCORED, S.SIGNED])
def test_scored_and_signed_need_a_result(target):
    refusal, _ = plan_status(_run(S.RUNNING), target)
    assert refusal and "no result" in refusal
    assert plan_status(_scored(S.RUNNING), target) == (None, False)


def test_a_no_show_has_no_result_to_sign():
    run = _run(S.PENDING)
    status_change(run, S.NO_SHOW)
    assert "no result" in plan_status(run, S.SCORED)[0]


def test_only_a_running_or_scored_run_is_signed():
    refusal, _ = plan_status(_run(S.PENDING, **SCORED_RESULT), S.SIGNED)
    assert refusal and "Running or Scored" in refusal


def test_a_signed_run_only_reopens_as_scored_and_keeps_its_result():
    run = _scored(S.SIGNED)
    for target in (S.PENDING, S.RUNNING, S.NO_SHOW):
        refusal, destroys = plan_status(run, target)
        assert refusal and "signed" in refusal and not destroys
    assert plan_status(run, S.SCORED) == (None, False)
    status_change(run, S.SCORED)
    run.refresh_from_db()
    assert (run.status, run.score, run.judge_log) == (S.SCORED, 55, SCORED_RESULT["judge_log"])


def test_reopening_a_scored_run_as_running_keeps_the_result():
    run = _scored()
    assert plan_status(run, S.RUNNING) == (None, False)
    status_change(run, S.RUNNING)
    run.refresh_from_db()
    assert (run.status, run.score) == (S.RUNNING, 55)


def test_a_run_already_there_is_left_alone():
    assert plan_status(_run(S.PENDING), S.PENDING)[0] == "already not started"


def test_the_bulk_bar_offers_only_not_started_no_show_and_scored_of_a_signed_run():
    assert [value for value, _ in BULK_STATUS_CHOICES] == [S.PENDING, S.NO_SHOW, S.SCORED]
    for target in (S.RUNNING, S.SIGNED):
        assert "judge screen" in plan_bulk_status(_run(S.PENDING), target)[0]
    assert "signed run" in plan_bulk_status(_scored(), S.SCORED)[0]
    assert plan_bulk_status(_scored(S.SIGNED), S.SCORED) == (None, False)
    assert plan_bulk_status(_scored(), S.PENDING) == (None, True)


# -- the page ---------------------------------------------------------------------------------


def _page(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))
    return stage, _runs_url(tournament, stage.league, stage)


def _said(response):
    return " | ".join(str(m) for m in get_messages(response.wsgi_request))


def test_set_status_moves_what_may_move_and_names_the_rest(client):
    stage, url = _page(client)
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
    assert (scored.status, scored.score, scored.judge_log) == (S.PENDING, 0, {})
    assert (no_show.status, no_show.judge_log) == (S.PENDING, {})
    assert (signed.status, signed.score) == (S.SIGNED, 70)
    said = _said(response)
    assert "2 runs set to Not started" in said and "Left 1 run(s) as they are" in said
    assert "signed off" in said


def test_set_status_scored_reopens_only_signed_runs(client):
    stage, url = _page(client)
    signed = RescueRunFactory(stage=stage, status=S.SIGNED, score=70, raw_score=70)
    pending = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(
        url, {"action": "set_status", "status": "scored", "run_id": [signed.pk, pending.pk]}
    )
    signed.refresh_from_db(), pending.refresh_from_db()
    assert (signed.status, signed.score) == (S.SCORED, 70)
    assert pending.status == S.PENDING
    assert "1 run set to Scored" in _said(response) and "only a signed run" in _said(response)


@pytest.mark.parametrize("target", ["running", "signed", "ready", "cancelled"])
def test_set_status_never_sets_the_statuses_of_the_judge_screen(client, target):
    stage, url = _page(client)
    run = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(url, {"action": "set_status", "status": target, "run_id": [run.pk]})
    run.refresh_from_db()
    assert run.status == S.PENDING
    assert "Pick the status to set" in _said(response)


def test_set_status_skips_a_run_changed_since_the_list_was_shown(client):
    stage, url = _page(client)
    run = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(
        url,
        {
            "action": "set_status",
            "status": "no_show",
            "run_id": [run.pk],
            f"version_{run.pk}": run.version + 1,
        },
    )
    run.refresh_from_db()
    assert run.status == S.PENDING
    assert response.status_code == 409
    assert response.context["refused"]
    assert response.context["draft"] == f"Status: {S.NO_SHOW.label}"


@pytest.mark.parametrize("post", [{}, {"status": ""}, {"status": "nonsense"}])
def test_set_status_without_a_valid_status_changes_nothing(client, post):
    stage, url = _page(client)
    run = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(url, {"action": "set_status", "run_id": [run.pk], **post})
    run.refresh_from_db()
    assert run.status == S.PENDING
    assert "Pick the status to set" in _said(response)


@pytest.mark.parametrize("action", ["set_status", "assign_judge", "delete"])
def test_a_bulk_action_with_no_run_ticked_is_refused(client, action):
    stage, url = _page(client)
    run = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(url, {"action": action, "status": "no_show", "judge": ""})
    assert RescueRun.objects.filter(pk=run.pk, status=S.PENDING).exists()
    assert "Tick at least one run first" in _said(response)


def test_assigning_a_judge_needs_a_pick_even_if_it_is_nobody(client):
    stage, url = _page(client)
    run = RescueRunFactory(stage=stage, status=S.PENDING)
    response = client.post(url, {"action": "assign_judge", "run_id": [run.pk]})
    assert "Pick a judge" in _said(response)
    response = client.post(url, {"action": "assign_judge", "run_id": [run.pk], "judge": ""})
    assert "Nobody judges 1 run now" in _said(response)


def test_the_bulk_bar_starts_hidden_and_each_row_names_the_statuses_that_wipe_it(client):
    stage, url = _page(client)
    scored = RescueRunFactory(stage=stage, status=S.SCORED, **SCORED_RESULT)
    page = client.get(url).content.decode()
    assert (
        'data-bulk-bar="run_id"' in page
        and "hidden>" in page.split('data-bulk-bar="run_id"')[1][:300]
    )
    assert 'data-wipes="pending"' in page
    assert scored.pk


# -- the run's edit page follows the same rules --------------------------------------------------


def _edit(client, run, **changes):
    """Post the run's edit form with ``changes`` as staff would; the run is re-read."""
    stage = run.stage
    tournament = stage.league.tournament
    client.force_login(_staff(tournament, "rescue.committee"))
    version = _edit_version(client, tournament, stage, run)
    url = _run_edit_url(tournament, stage.league, stage, run)
    response = client.post(url, _run_edit_data(run, version, **changes))
    run.refresh_from_db()
    return response


def test_a_signed_run_is_not_moved_on_the_edit_page_either(client):
    run = _scored(S.SIGNED)
    response = _edit(client, run, status="pending", score=0, time_seconds=0)
    assert response.status_code == 400 and run.status == S.SIGNED
    assert run.score == 55 and "signed off" in response.content.decode().lower()


def test_clearing_the_score_in_the_form_wipes_what_the_form_does_not_show(client):
    run = _scored()
    assert _edit(client, run, status="pending", score=0, time_seconds=0).status_code == 302
    assert (run.status, run.score, run.raw_score, run.time_seconds, run.judge_log) == (
        S.PENDING,
        0,
        0,
        0,
        {},
    )


def test_the_bulk_judge_list_starts_with_nothing_ticked_not_even_nobody_yet(client):
    """Left to itself the list ticks its "Nobody yet" row, and an untouched bar would unassign."""
    stage, url = _page(client)
    RescueRunFactory(stage=stage, status=S.PENDING)
    page = client.get(url).content.decode()
    judge = page.split('id="bulk-judge"')[1].split('id="bulk-status"')[0]
    assert 'type="radio"' in judge and "checked" not in judge
