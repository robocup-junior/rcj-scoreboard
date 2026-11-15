"""Rescue runs as inspection occasions: warn / block / no gate at the judge screen."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory
from inspection.models import Inspection, InspectionCondition
from inspection.sports import hooks_for
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from rescue.inspection_gate import KIND
from rescue.models import RescueRun
from rescue.tests.test_judging_simulation import _judge_url, _simulation_run, _simulation_stage
from rescue.tests.test_views import _member, _staff

pytestmark = pytest.mark.django_db

run_occasion = KIND.key


def _setup(on_missing="warn", mode="every_game"):
    tournament = TournamentFactory(is_public=False)
    stage = _simulation_stage(tournament)
    league = stage.league
    if mode is not None:
        LeagueInspectionFactory(league=league, mode=mode, robots_per_team=1, on_missing=on_missing)
    team = TeamFactory(league=league)
    run = _simulation_run(stage, team=team, status=RescueRun.Status.PENDING)
    return tournament, stage, team, run


def _host(client, tournament):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))


def test_run_warns_when_on_missing_warn(client):
    tournament, stage, team, run = _setup("warn")
    _host(client, tournament)
    html = client.get(_judge_url(tournament, stage.league, stage, run)).content.decode()
    assert f"{team.name}: the robot needs an inspection before this run." in html
    assert html.count("needs an inspection") == 1  # said once
    assert "robot 1" not in html and "before this match" not in html
    assert "This league only warns, so the run can still be scored." in html
    resp = client.post(
        _judge_url(tournament, stage.league, stage, run), {"score": 10, "minutes": 1, "seconds": 0}
    )
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_run_blocked_when_block(client):
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    url = _judge_url(tournament, stage.league, stage, run)
    html = client.get(url).content.decode()
    assert "Cannot be judged" in html
    assert 'name="score"' not in html
    resp = client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert "cannot play: the robot needs an inspection before this run" in " ".join(
        str(m) for m in get_messages(resp.wsgi_request)
    )


def test_passed_inspection_for_the_run_lifts_the_block(client):
    tournament, stage, team, run = _setup("block")
    robot = RobotFactory(team=team, number=1)
    InspectionFactory(robot=robot, occasion=run_occasion(run))
    _host(client, tournament)
    url = _judge_url(tournament, stage.league, stage, run)
    assert "before-run" not in client.get(url).content.decode()
    client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


@pytest.mark.parametrize("kind", ["no_points", "ignore"])
def test_run_no_message_without_points(client, kind):
    tournament, stage, _team, run = (
        _setup("ignore", mode="every_game") if kind == "ignore" else _setup(mode=None)
    )
    _host(client, tournament)
    url = _judge_url(tournament, stage.league, stage, run)
    assert "before-run" not in client.get(url).content.decode()
    client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_rescue_next_occasion_is_next_run():
    _tournament, stage, team, _run = _setup()
    now = timezone.now()
    _simulation_run(stage, team=team, start_time=now - datetime.timedelta(hours=1), status="scored")
    soon = _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=1))
    _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=2))
    _simulation_run(
        stage, team=team, start_time=now + datetime.timedelta(minutes=5), status="scored"
    )
    occasion = hooks_for("rescue").next_occasion(team, now)
    assert occasion.key == run_occasion(soon)
    assert occasion.label.startswith("run ") and " at " in occasion.label


def test_deleting_a_run_deletes_its_inspections():
    _tournament, _stage, team, run = _setup()
    robot = RobotFactory(team=team, number=1)
    InspectionFactory(robot=robot, occasion=run_occasion(run))
    keep = InspectionFactory(robot=robot, occasion="")
    run.delete()
    assert list(Inspection.objects.all()) == [keep]


def test_condition_met_at_a_run(client):
    tournament, stage, team, run = _setup("warn")
    robot = RobotFactory(team=team, number=1)
    inspection = InspectionFactory(robot=robot, result="conditional")
    condition = InspectionCondition.objects.create(inspection=inspection, text="Tape the battery")
    client.force_login(_staff(tournament, "rescue.inspector"))  # no results.enter
    assert (
        client.post(_confirm_url(tournament, stage, run), {"condition": condition.pk}).status_code
        == 403
    )
    _host(client, tournament)
    resp = client.post(_confirm_url(tournament, stage, run), {"condition": condition.pk})
    assert resp.status_code == 302
    condition.refresh_from_db()
    assert condition.met_occasion == run_occasion(run)
    inspection.refresh_from_db()
    assert inspection.cleared_at is not None


def _confirm_url(tournament, stage, run):
    return reverse(
        "rescue:stage_run_inspection_confirm",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _edit(client, tournament, stage, run, data):
    url = reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    return client.post(url, data), url


def _edit_data(run, **over):
    from rescue.run_writes import run_version

    data = {
        "field": run.field_id,
        "team": run.team_id,
        "status": run.status,
        "score": run.score,
        "time_seconds": run.time_seconds,
        "adjustment": run.adjustment,
        "comment": "",
        "normalization_group": "",
        "start_time": "",
        "version": run_version(run),
    }
    data.update(over)
    return data


def test_run_edit_refuses_scoring_when_blocked_but_allows_schedule(client):
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    resp, url = _edit(client, tournament, stage, run, _edit_data(run, score=50, status="scored"))
    assert resp.status_code == 400
    assert "cannot play" in resp.content.decode()
    run.refresh_from_db()
    assert (run.score, run.status) == (0, RescueRun.Status.PENDING)
    html = client.get(url).content.decode()
    assert 'name="score"' in html and "disabled" in html.split('name="score"')[1].split(">")[0]
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, comment="moved"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.comment == "moved"


def test_run_edit_scores_when_only_warning(client):
    tournament, stage, _team, run = _setup("warn")
    _host(client, tournament)
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, score=50, status="scored"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_a_late_or_running_run_is_still_the_next_occasion():
    _tournament, stage, team, _run = _setup()
    RescueRun.objects.filter(team=team).delete()
    now = timezone.now()
    late = _simulation_run(
        stage, team=team, start_time=now - datetime.timedelta(minutes=20), status="pending"
    )
    _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=1))
    assert hooks_for("rescue").next_occasion(team, now).key == run_occasion(late)
    late.status = "running"
    late.save()
    assert hooks_for("rescue").next_occasion(team, now).key == run_occasion(late)


def test_run_label_names_the_stage_only_when_the_team_runs_in_several():
    from core.tests.factories import StageFactory
    from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
    from rescue.inspection_gate import run_label

    _tournament, stage, team, run = _setup()
    assert run_label(run) == "run 1"
    other = StageFactory(
        league=stage.league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )
    _simulation_run(other, team=team)
    assert run_label(run) == f"{stage.name} run 1"


def test_deleting_a_run_marks_its_inspections_removed_with_run():
    from auditlog.models import LogEntry

    _tournament, _stage, team, run = _setup()
    robot = RobotFactory(team=team, number=1)
    inspection = InspectionFactory(robot=robot, occasion=run_occasion(run))
    pk = inspection.pk
    run.delete()
    entry = LogEntry.objects.filter(
        content_type__model="inspection", object_pk=str(pk), action=LogEntry.Action.DELETE
    ).get()
    assert entry.additional_data["removed_with"] == "run"


def test_a_pre_run_inspection_is_gameplay_and_names_its_run_in_the_log():
    from auditlog.models import LogEntry

    _tournament, _stage, team, run = _setup()
    robot = RobotFactory(team=team, number=1)
    inspection = InspectionFactory(robot=robot, occasion=run_occasion(run))
    entry = LogEntry.objects.filter(
        content_type__model="inspection",
        object_pk=str(inspection.pk),
        action=LogEntry.Action.CREATE,
    ).get()
    assert entry.additional_data["context"] == "gameplay"
    assert entry.additional_data["involves"]["match_id"] == run.pk
    assert entry.additional_data["involves"]["match_code"] == "run 1"
