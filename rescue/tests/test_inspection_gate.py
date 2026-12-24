"""Rescue runs as inspection occasions: warn / block / no gate at the judge screen."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory
from inspection.models import Inspection, InspectionCondition, InspectionResult
from inspection.sports import hooks_for
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.inspection_gate import KIND, run_label
from rescue.models import RescueRun
from rescue.run_writes import run_version
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory, RescueRunFactory
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.maze_map_editor_helpers import _maze_map_document, _maze_stage
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _member,
    _run_stage,
    _simulation_run,
    _simulation_stage,
    _staff,
)
from tests.world import module_world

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


def build_block():
    return _setup("block")


def build_warn():
    return _setup("warn")


block_world = module_world(build_block)
warn_world = module_world(build_warn)


def _host(client, tournament):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))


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


def _said(resp):
    return " ".join(str(m) for m in get_messages(resp.wsgi_request))


def test_a_blocked_run_cannot_be_judged_or_scored_but_its_schedule_and_no_show_stay_editable(
    client, block_world
):
    tournament, stage, team, run = block_world
    _host(client, tournament)
    url = _judge_url(tournament, stage.league, stage, run)
    html = client.get(url).content.decode()
    assert "Cannot be judged" in html
    assert 'name="score"' not in html
    resp = client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    assert resp.status_code == 400
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert "cannot play: the robot needs an inspection before this run" in _said(resp)
    assert resp.context["form"]["score"].value() == "10"  # the entry stays, to save once cleared

    # the run edit page refuses a result but allows the schedule
    resp, edit_url = _edit(
        client, tournament, stage, run, _edit_data(run, score=50, status="scored")
    )
    assert resp.status_code == 400
    assert "cannot play" in resp.content.decode()
    run.refresh_from_db()
    assert (run.score, run.status) == (0, RescueRun.Status.PENDING)
    html = client.get(edit_url).content.decode()
    assert 'name="score"' in html and "disabled" in html.split('name="score"')[1].split(">")[0]
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, comment="moved"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.comment == "moved"
    # a request without the status and result fields (the locked form disables them) still saves
    data = _edit_data(run, comment="moved again")
    for name in ("status", "score", "time_seconds", "adjustment"):
        del data[name]
    resp, _ = _edit(client, tournament, stage, run, data)
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.comment == "moved again"
    assert (run.score, run.status) == (0, RescueRun.Status.PENDING)

    # a no-show needs no inspection, and back to Not started is a schedule edit
    statuses = [v for v, _ in client.get(edit_url).context["form"].fields["status"].choices]
    assert "no_show" in statuses and "scored" not in statuses
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, status="no_show"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.NO_SHOW, 0)
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, status="pending"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    statuses = [v for v, _ in client.get(edit_url).context["form"].fields["status"].choices]
    assert "pending" in statuses and "scored" not in statuses

    # the gate asks about the team the form saves, not only the run's current team
    run.team = None
    run.save()
    resp, _ = _edit(
        client, tournament, stage, run, _edit_data(run, team=team.pk, score=50, status="scored")
    )
    assert resp.status_code == 400
    assert "cannot play" in resp.content.decode()
    run.refresh_from_db()
    assert (run.team_id, run.score, run.status) == (None, 0, RescueRun.Status.PENDING)
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, team=team.pk))
    assert resp.status_code == 302  # assigning the team alone is a schedule edit
    run.refresh_from_db()
    assert run.team_id == team.pk

    # the locked form omits its disabled result fields; giving the run to a cleared team keeps
    # the run's values instead of refusing the missing fields
    cleared = TeamFactory(league=stage.league)
    InspectionFactory(robot=RobotFactory(team=cleared, number=1), occasion=KIND.key(run))
    data = _edit_data(run, team=cleared.pk)
    for name in ("score", "time_seconds", "adjustment"):
        del data[name]
    resp, _ = _edit(client, tournament, stage, run, data)
    assert resp.status_code == 302
    run.refresh_from_db()
    assert (run.team_id, run.score, run.status) == (cleared.pk, 0, RescueRun.Status.PENDING)

    # a passed inspection for the run lifts the block
    assert "before-run" not in client.get(url).content.decode()
    client.post(url, {"score": 10, "minutes": 1, "seconds": 0})
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_a_warned_run_scores_and_a_condition_is_met_at_the_run_by_whoever_may_enter_results(
    client, warn_world
):
    tournament, stage, team, run = warn_world
    _host(client, tournament)
    robot = RobotFactory(team=team, number=1)
    inspection = InspectionFactory(robot=robot, result="conditional")
    condition = InspectionCondition.objects.create(inspection=inspection, text="Tape the battery")
    client.force_login(_staff(tournament, "rescue.inspector"))  # no results.enter
    forbidden = client.post(_confirm_url(tournament, stage, run), {"condition": condition.pk})
    assert forbidden.status_code == 403
    _host(client, tournament)
    resp = client.post(_confirm_url(tournament, stage, run), {"condition": condition.pk})
    assert resp.status_code == 302
    condition.refresh_from_db()
    assert condition.met_occasion == KIND.key(run)
    inspection.refresh_from_db()
    assert inspection.cleared_at is not None

    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, score=50, status="scored"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_a_teams_next_occasion_is_its_next_unscored_run_and_labels_name_the_stage_if_needed(
    warn_world,
):
    _tournament, stage, team, run = warn_world
    assert run_label(run) == f"run #{run.reference} (team run 1)"
    other = StageFactory(
        league=stage.league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )
    _simulation_run(other, team=team)
    assert run_label(run) == f"{stage.name} run #{run.reference} (team run 1)"
    RescueRun.objects.filter(team=team).delete()

    now = timezone.now()
    _simulation_run(stage, team=team, start_time=now - datetime.timedelta(hours=1), status="scored")
    soon = _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=1))
    _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=2))
    _simulation_run(
        stage, team=team, start_time=now + datetime.timedelta(minutes=5), status="scored"
    )
    occasion = hooks_for("rescue").next_occasion(team, now)
    assert occasion.key == KIND.key(soon)
    assert occasion.label.startswith("run ") and " at " in occasion.label

    # a late or running run is still the next occasion
    RescueRun.objects.filter(team=team).delete()
    late = _simulation_run(
        stage, team=team, start_time=now - datetime.timedelta(minutes=20), status="pending"
    )
    _simulation_run(stage, team=team, start_time=now + datetime.timedelta(hours=1))
    assert hooks_for("rescue").next_occasion(team, now).key == KIND.key(late)
    late.status = "running"
    late.save()
    assert hooks_for("rescue").next_occasion(team, now).key == KIND.key(late)


# clause: IN-04.q48-1
# clause: IN-04.q58-3
@pytest.mark.sweep
def test_a_runs_inspections_are_logged_with_it_and_go_with_it(client, warn_world):
    tournament, _stage, team, run = warn_world
    robot = RobotFactory(team=team, number=1)
    inspection = InspectionFactory(robot=robot, occasion=KIND.key(run), result="conditional")
    entry = LogEntry.objects.filter(
        content_type__model="inspection",
        object_pk=str(inspection.pk),
        action=LogEntry.Action.CREATE,
    ).get()
    assert entry.additional_data["context"] == "gameplay"  # a pre-run inspection is gameplay
    assert entry.additional_data["involves"]["match_id"] == run.pk
    assert entry.additional_data["involves"]["match_code"] == f"run #{run.reference} (team run 1)"
    keep = InspectionFactory(robot=robot, occasion="")
    result = InspectionResult.objects.create(
        inspection=inspection, criterion_key="weight_g", value_number=1200, passed=True
    )
    condition = InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    rows = [
        ("inspection", inspection.pk),
        ("inspectionresult", result.pk),
        ("inspectioncondition", condition.pk),
    ]
    run.delete()
    assert list(Inspection.objects.all()) == [keep]
    for model, pk in rows:
        entry = LogEntry.objects.filter(
            content_type__model=model, object_pk=str(pk), action=LogEntry.Action.DELETE
        ).get()
        assert entry.additional_data["removed_with"] == "run"

    _host(client, tournament)
    page = client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert page.status_code == 200
    shown = {
        (row["entry"].content_type.model, int(row["entry"].object_pk)): row["removed_with"]
        for row in page.context["rows"]
        if row["entry"].action == LogEntry.Action.DELETE
    }
    assert {key: shown[key] for key in rows} == dict.fromkeys(rows, "removed with the run")
    html = page.content.decode()
    assert html.count('<span class="small text-muted text-nowrap">removed with the run</span>') == 3


def test_another_tournaments_run_gets_only_the_team_error(warn_world):
    """The key may name any run; the error does not tell whether another team's run is open."""
    _tournament, _stage, team, _run = warn_world
    robot = RobotFactory(team=team, number=1)
    _other, _other_stage, _other_team, other_run = _setup()
    other_run.status = RescueRun.Status.SCORED
    other_run.save()
    setup = team.league.inspection_setup
    error = KIND.occasion_error(robot, setup, KIND.key(other_run))
    assert error == "That is not a run of this team."


def _line_run(on_missing):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    LeagueInspectionFactory(
        league=stage.league, mode="every_game", robots_per_team=1, on_missing=on_missing
    )
    map_ = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    run = RescueRunFactory(
        stage=stage, map=map_, team=TeamFactory(league=stage.league), status="pending"
    )
    return tournament, stage, run, {"tiles": {"4": ["checkpoint"]}, "LoPs": [0, 0]}


def _maze_run(on_missing):
    tournament = TournamentFactory(is_public=False)
    stage = _maze_stage(tournament)
    LeagueInspectionFactory(
        league=stage.league, mode="every_game", robots_per_team=1, on_missing=on_missing
    )
    map_ = RescueMazeMapFactory(stage=stage, definition=_maze_map_document())
    run = RescueRunFactory(
        stage=stage, map=map_, team=TeamFactory(league=stage.league), status="pending"
    )
    return tournament, stage, run, {"tiles": {"1,1,0": {"scored_checkpoint": True}}, "LoPs": 0}


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("make_run", "judge_name"),
    [(_line_run, "stage_run_judge_line"), (_maze_run, "stage_run_judge_maze")],
)
def test_line_and_maze_judge_posts_follow_the_inspection_gate(client, make_run, judge_name):
    """Blocked: the judge POST writes nothing; warn-only: it scores (simulation: above)."""
    tournament, stage, run, payload = make_run("block")
    _host(client, tournament)
    url = reverse(
        f"rescue:{judge_name}",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    resp = client.post(url, {"judge_log_json": json.dumps(payload)})
    assert resp.status_code == 400
    assert resp.context["judge_log"] == payload  # the ticks stay on the page
    assert "data-judge-log-input" in resp.content.decode()
    run.refresh_from_db()
    assert (run.status, run.score, run.raw_score) == (RescueRun.Status.PENDING, 0, 0)
    assert "cannot play" in _said(resp)

    stage.league.inspection_setup.on_missing = "warn"
    stage.league.inspection_setup.save()
    assert client.post(url, {"judge_log_json": json.dumps(payload)}).status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED
    assert run.score > 0


@pytest.mark.sweep
def test_an_open_conditional_recorded_after_the_runs_day_blocks_until_a_newer_pass(block_world):
    """A run left over from yesterday, inspected today as Conditional: its open conditions block
    the run like a same-day record's would, and confirming them clears that record. Whichever is
    newer decides: a Pass recorded after replaces an open Conditional."""
    from inspection.service import tournament_today

    tournament, stage, _team, _run = block_world
    today = tournament_today(tournament)
    day = datetime.timedelta(days=1)
    user = _member(tournament, TournamentMembership.Role.HOST)

    def left_over():
        team = TeamFactory(league=stage.league)
        run = _simulation_run(stage, team=team, status=RescueRun.Status.PENDING)
        run.start_time = timezone.now() - day
        run.save()
        return RobotFactory(team=team, number=1), run

    for earlier_pass in (False, True):
        robot, run = left_over()
        if earlier_pass:
            InspectionFactory(robot=robot, inspection_date=today - 2 * day)
        inspection = InspectionFactory(
            robot=robot, occasion=KIND.key(run), inspection_date=today, result="conditional"
        )
        condition = InspectionCondition.objects.create(
            inspection=inspection, text="Tape the battery"
        )
        [block] = KIND.block(run)
        assert block.blocked
        assert block.robots[0].inspection == inspection
        assert [c.pk for c in block.robots[0].open_conditions] == [condition.pk]
        assert KIND.confirm_conditions(run, [condition.pk], user=user, via="web") == 1
        inspection.refresh_from_db()
        assert inspection.cleared_at is not None
        assert KIND.block(run) == []

    # the run's own record, made today, is newer than an open Conditional from before
    robot, run = left_over()
    old = InspectionFactory(robot=robot, inspection_date=today - 2 * day, result="conditional")
    InspectionCondition.objects.create(inspection=old, text="Tape the battery")
    InspectionFactory(robot=robot, occasion=KIND.key(run), inspection_date=today)
    assert KIND.block(run) == []

    # on the run's own day: a plain Pass recorded after the run's Conditional replaces it
    robot = RobotFactory(team=TeamFactory(league=stage.league), number=1)
    run = _simulation_run(stage, team=robot.team, status=RescueRun.Status.PENDING)
    conditional = InspectionFactory(robot=robot, occasion=KIND.key(run), result="conditional")
    InspectionCondition.objects.create(inspection=conditional, text="Tape the battery")
    assert KIND.block(run)[0].robots[0].needs == ("conditions",)
    InspectionFactory(robot=robot, inspection_date=conditional.inspection_date)  # newer pk
    assert all("conditions" not in r.needs for b in KIND.block(run) for r in b.robots)
