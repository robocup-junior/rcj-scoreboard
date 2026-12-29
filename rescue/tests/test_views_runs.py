"""Rescue runs list on the Runs page: filters, bulk delete, run edit and denials."""

import pytest
from django.contrib.messages import get_messages

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.rules.service import time_limit
from rescue.tests.factories import (
    RescueRunFactory,
)
from rescue.tests.views_helpers import (
    _edit_version,
    _member,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _runs_url,
    _staff,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a Line stage, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    return (
        tournament,
        _run_stage(tournament),
        _member(tournament, TournamentMembership.Role.HOST),
        _staff(tournament, "rescue.committee"),
    )


world = module_world(build_world)


def _stage(world):
    """A stage of its own in the world's league, so a test starts with no runs and no rounds."""
    tournament, stage, *_ = world
    return _run_stage(tournament, league=stage.league)


# ---------------------------------------------------------------------------
# Run overview: filters, bulk delete, edit
# ---------------------------------------------------------------------------


def test_the_bulk_delete_removes_unplayed_runs_and_reports_the_played_ones_it_skipped(
    client, world
):
    tournament, _stage0, host, committee = world
    stage = _stage(world)
    url = _runs_url(tournament, stage.league, stage)
    client.force_login(host)
    runs = [RescueRunFactory(stage=stage) for _ in range(2)]
    resp = client.post(url, {"action": "delete", "run_id": [run.pk for run in runs]})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0

    for user in (committee, host):
        runs = {status: RescueRunFactory(stage=stage, status=status) for status in RescueRun.Status}
        client.force_login(user)
        resp = client.post(url, {"action": "delete", "run_id": [run.pk for run in runs.values()]})
        assert resp.status_code in (302, 303)
        remaining = set(RescueRun.objects.filter(stage=stage).values_list("status", flat=True))
        assert remaining == {
            RescueRun.Status.RUNNING,
            RescueRun.Status.SCORED,
            RescueRun.Status.SIGNED,
            RescueRun.Status.NO_SHOW,
        }
        texts = [str(m) for m in get_messages(resp.wsgi_request)]
        assert "Deleted 1 run(s)." in texts
        assert any(text.startswith("Skipped 4 played run(s)") for text in texts)
        RescueRun.objects.filter(stage=stage).delete()


def test_the_run_edit_page_saves_refuses_a_stale_form_and_lets_each_role_do_its_part(client, world):
    tournament, _stage0, host, committee = world
    stage = _stage(world)
    url_of = lambda run: _run_edit_url(tournament, stage.league, stage, run)  # noqa: E731
    client.force_login(host)
    run = RescueRunFactory(stage=stage, adjustment=0, status=RescueRun.Status.PENDING)
    version = _edit_version(client, tournament, stage, run)
    scored = _run_edit_data(
        run, version, status=RescueRun.Status.SCORED, score=42, time_seconds=90, adjustment=-5
    )
    assert client.post(url_of(run), scored).status_code in (302, 303)
    run.refresh_from_db()
    assert (run.status, run.score, run.adjustment) == (RescueRun.Status.SCORED, 42, -5)

    # A host who opened the form before a judge scored the run must not save PENDING/0 over it.
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    stale_version = _edit_version(client, tournament, stage, run)
    judged = RescueRun.objects.get(pk=run.pk)
    judged.status = RescueRun.Status.SCORED
    judged.score = 120
    judged.save()
    resp = client.post(
        url_of(run),
        _run_edit_data(run, stale_version, status=RescueRun.Status.PENDING, score=0),
    )
    assert resp.status_code == 409
    assert resp.context["form"].stale
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)
    # Keep the draft and the original token. Retrying cannot overwrite the judge.
    assert resp.context["run_version"] == stale_version
    assert str(resp.context["form"]["score"].value()) == "0"
    assert b"data-stale-reload" in resp.content

    data = _run_edit_data(run, "", score=0)  # a post without a version is refused too
    del data["version"]
    assert client.post(url_of(run), data).status_code == 409
    run.refresh_from_db()
    assert run.score == 120

    # the host changes a signed run
    signed = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED, score=80)
    version = _edit_version(client, tournament, stage, signed)
    resp = client.post(url_of(signed), _run_edit_data(signed, version, score=85))
    assert resp.status_code in (302, 303)
    signed.refresh_from_db()
    assert (signed.status, signed.score) == (RescueRun.Status.SIGNED, 85)

    # No show typed in the form scores 0 over the whole run limit; corrected to a real run of
    # 0 points, the typed time is the result and the wipe of its log is counted
    gone = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)

    def edit(**changes):
        data = _run_edit_data(gone, _edit_version(client, tournament, stage, gone), **changes)
        assert client.post(url_of(gone), data).status_code == 302
        gone.refresh_from_db()
        return (gone.status, gone.score, gone.time_seconds)

    limit = time_limit(stage.pk)
    assert edit(status="no_show", score=50, time_seconds=30) == ("no_show", 0, limit)
    assert edit(status="scored", time_seconds=300) == ("scored", 0, 300)
    assert gone.judge_log == {}
    gone.judge_log = {"tiles": {"1": 1}}
    gone.save()
    edit(status="pending", score=0, time_seconds=0)
    assert gone.judge_log == {"generation": 1}

    # the committee signs off a scored run
    client.force_login(committee)
    version = _edit_version(client, tournament, stage, run)
    resp = client.post(
        url_of(run), _run_edit_data(run, version, status=RescueRun.Status.SIGNED, score=120)
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SIGNED
