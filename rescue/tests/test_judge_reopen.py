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
