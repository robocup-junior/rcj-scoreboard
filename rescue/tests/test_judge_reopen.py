"""Reopening a submitted run: the committee hands it back to the judge, with a reason in Activity."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import TournamentMembership
from rescue.judge import signing
from rescue.judge.models import RunSignature
from rescue.models import RescueRun
from rescue.tests.judge_views_helpers import LOG, JudgedRun, saved
from rescue.tests.views_helpers import _member, _staff

pytestmark = pytest.mark.django_db


def submitted(client, *, disagree=False):
    world = JudgedRun(client)
    world.started()
    captain = {"agrees": False, "comment": "A point is missing."} if disagree else {}
    world.sign_both(**captain)
    assert world.post("submit", {"log": LOG}).status_code == 200
    return world


def reopen_url(world):
    stage = world.stage
    return reverse(
        "rescue:stage_run_reopen",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": world.run.pk,
        },
    )


def test_a_reopen_needs_a_reason_and_changes_nothing_without_it(client):
    world = submitted(client)
    client.force_login(_member(world.tournament, TournamentMembership.Role.HOST))
    client.post(reopen_url(world), {"reason": "  "})
    assert world.refresh().status == RescueRun.Status.SIGNED
    assert RunSignature.objects.filter(run=world.run).count() == 2


def test_a_reopen_clears_both_signatures_hands_the_run_back_and_writes_to_activity(client):
    world = submitted(client, disagree=True)
    assert signing.is_disputed(world.run)
    host = _member(world.tournament, TournamentMembership.Role.HOST)
    client.force_login(host)
    client.post(reopen_url(world), {"reason": "The captain misread the score"})

    run = world.refresh()
    assert run.status == RescueRun.Status.RUNNING
    assert not RunSignature.objects.filter(run=run).exists() and not signing.is_disputed(run)
    assert RunSignature.every.filter(run=run).count() == 2  # withdrawn, not deleted
    gone = RunSignature.every.filter(run=run).first()
    assert (gone.withdrawn_by, gone.withdrawn_reason) == (
        host,
        "Reopened: The captain misread the score",
    )
    page = client.get(
        reverse(
            "rescue:stage_run",
            kwargs={
                "slug": world.tournament.slug,
                "abbrev": world.stage.league.abbrev,
                "pk": world.stage.pk,
                "run_pk": world.run.pk,
            },
        )
    ).content.decode()
    assert "Withdrawn signatures" in page and "The captain misread the score" in page
    log = saved(run)
    assert "submitted" not in log
    assert [(r["by"]["id"], r["reason"]) for r in log["reopened"]] == [
        (host.pk, "The captain misread the score")
    ]
    reasons = [
        e.additional_data.get("reason")
        for e in LogEntry.objects.get_for_object(run)
        if e.additional_data
    ]
    assert "The captain misread the score" in reasons
    # handed back to the judge: open again, and the reopen survives the judge's drafts
    client.force_login(world.judge)
    assert world.put(LOG).status_code == 200
    assert saved(world.refresh())["reopened"]
    world.sign_both()
    assert world.post("submit", {"log": LOG}).json()["status"] == "signed"
    assert len(saved(world.refresh())["reopened"]) == 1


def test_a_committee_member_reopens_a_finished_run_once(client):
    world = submitted(client)
    client.force_login(_staff(world.tournament, "rescue.committee"))
    run_page = client.get(
        reverse(
            "rescue:stage_run",
            kwargs={
                "slug": world.tournament.slug,
                "abbrev": world.stage.league.abbrev,
                "pk": world.stage.pk,
                "run_pk": world.run.pk,
            },
        )
    )
    assert run_page.context["can_reopen"] is True
    client.post(reopen_url(world), {"reason": "x"})
    assert world.refresh().status == RescueRun.Status.RUNNING
    client.post(reopen_url(world), {"reason": "again"})  # a Running run is not finished
    assert len(saved(world.refresh())["reopened"]) == 1


def test_reopening_a_run_scored_without_advance_counts_it_as_advanced(client):
    world = JudgedRun(client, status=RescueRun.Status.SCORED, score=120)
    client.force_login(_member(world.tournament, TournamentMembership.Role.HOST))
    client.post(reopen_url(world), {"reason": "x"})
    assert saved(world.refresh())["start"]["advanced"] is True


def staff_edit(client, world, **changes):
    """The host saves the run form with ``changes``."""
    stage = world.stage
    url = reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": world.run.pk,
        },
    )
    run = world.refresh()
    client.force_login(_member(world.tournament, TournamentMembership.Role.HOST))
    data = {
        "round": run.round_id or "",
        "team": run.team_id,
        "field": run.field_id or "",
        "map": run.map_id,
        "status": run.status,
        "score": run.score,
        "time_seconds": run.time_seconds,
        "adjustment": 0,
        "version": client.get(url).context["run_version"],
        **changes,
    }
    assert client.post(url, data).status_code == 302
    client.force_login(world.judge)


@pytest.mark.parametrize("back", ["reopen", "staff"])
def test_a_typed_never_submitted_score_survives_going_back_to_running(client, back):
    world = JudgedRun(client, status=RescueRun.Status.SCORED, score=120, raw_score=120)
    if back == "reopen":
        client.force_login(_member(world.tournament, TournamentMembership.Role.HOST))
        client.post(reopen_url(world), {"reason": "x"})
        client.force_login(world.judge)
    else:
        staff_edit(client, world, status=RescueRun.Status.RUNNING)
    assert world.refresh().status == RescueRun.Status.RUNNING
    world.sign_both()
    stale = {"role": "captain", "name": "Cap Tain", "agrees": True, "score": 100}
    assert world.post("sign", stale).json()["error"] == "score_changed"
    stale = {**stale, "score": 120, "time_seconds": 77}
    assert world.post("sign", stale).json()["error"] == "score_changed"
    # a new score on a Running run needs the captain's answer again
    staff_edit(client, world, score=90)
    assert not RunSignature.objects.filter(run=world.run, role=RunSignature.Role.CAPTAIN).exists()
    world.sign_both()
    assert world.post("submit", {"log": {"v": 2}}).status_code == 200
    assert world.refresh().score == 90


def test_disputed_is_read_from_the_captains_row_for_the_run_page_and_the_runs_list(client):
    world = submitted(client, disagree=True)
    client.force_login(world.host)
    kwargs = {
        "slug": world.tournament.slug,
        "abbrev": world.stage.league.abbrev,
        "pk": world.stage.pk,
    }
    page = client.get(reverse("rescue:stage_run", kwargs={**kwargs, "run_pk": world.run.pk}))
    assert page.context["disputed"] is True
    runs = client.get(reverse("rescue:stage_runs", kwargs=kwargs))
    assert [r.disputed for r in runs.context["runs"]] == [True]


def test_a_simulation_run_cannot_be_reopened(client):
    from rescue.tests.views_helpers import _run_stage, _simulation_run

    world = submitted(client)
    stage = _run_stage(world.tournament, stage_type="simulation", league=world.stage.league)
    run = _simulation_run(stage, status=RescueRun.Status.SCORED)
    client.force_login(_member(world.tournament, TournamentMembership.Role.HOST))
    url = reverse(
        "rescue:stage_run_reopen",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    assert client.post(url, {"reason": "x"}).status_code == 404


def test_staff_moving_a_judged_simulation_run_back_to_running_leaves_its_log_alone(client):
    from rescue.tests.views_helpers import _run_stage, _simulation_run

    stage = _run_stage(stage_type="simulation")
    log = {"manual_entry": True, "score": 50}
    run = _simulation_run(stage, status=RescueRun.Status.SCORED, score=50, judge_log=log)
    tournament = stage.league.tournament
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    data = {
        "team": run.team_id or "",
        "field": run.field_id,
        "status": RescueRun.Status.RUNNING,
        "score": 50,
        "time_seconds": run.time_seconds,
        "adjustment": 0,
        "version": client.get(url).context["run_version"],
    }
    assert client.post(url, data).status_code == 302
    run.refresh_from_db()
    assert (run.status, run.judge_log) == (RescueRun.Status.RUNNING, log)
