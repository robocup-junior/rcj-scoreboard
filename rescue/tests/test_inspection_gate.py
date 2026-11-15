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
from rescue.inspection_gate import run_occasion
from rescue.models import RescueRun
from rescue.tests.test_judging_simulation import _judge_url, _simulation_run, _simulation_stage
from rescue.tests.test_views import _member, _staff

pytestmark = pytest.mark.django_db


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
    assert f"{team.name}: the robot is not inspected" in html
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
    assert "cannot be judged" in html
    assert 'name="score"' not in html
    resp = client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert "cannot play" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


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
    _simulation_run(stage, team=team, start_time=now - datetime.timedelta(hours=1))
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
