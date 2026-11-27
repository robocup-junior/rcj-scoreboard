"""Rescue runs as inspection occasions: warn / block / no gate at the judge screen."""

import datetime
import json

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
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory, RescueRunFactory
from rescue.tests.test_judging_line import _map_with_two_checkpoints
from rescue.tests.test_judging_simulation import _judge_url, _simulation_run, _simulation_stage
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition, _maze_stage
from rescue.tests.views_helpers import _member, _run_stage, _staff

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
    InspectionFactory(robot=robot, occasion=KIND.key(run))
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
    assert occasion.key == KIND.key(soon)
    assert occasion.label.startswith("run ") and " at " in occasion.label


def test_deleting_a_run_deletes_its_inspections():
    _tournament, _stage, team, run = _setup()
    robot = RobotFactory(team=team, number=1)
    InspectionFactory(robot=robot, occasion=KIND.key(run))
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
    assert condition.met_occasion == KIND.key(run)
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
    assert hooks_for("rescue").next_occasion(team, now).key == KIND.key(late)
    late.status = "running"
    late.save()
    assert hooks_for("rescue").next_occasion(team, now).key == KIND.key(late)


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
    inspection = InspectionFactory(robot=robot, occasion=KIND.key(run))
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
    inspection = InspectionFactory(robot=robot, occasion=KIND.key(run))
    entry = LogEntry.objects.filter(
        content_type__model="inspection",
        object_pk=str(inspection.pk),
        action=LogEntry.Action.CREATE,
    ).get()
    assert entry.additional_data["context"] == "gameplay"
    assert entry.additional_data["involves"]["match_id"] == run.pk
    assert entry.additional_data["involves"]["match_code"] == "run 1"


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
    map_ = RescueMazeMapFactory(stage=stage, definition=_cms_maze_map_definition())
    run = RescueRunFactory(
        stage=stage, map=map_, team=TeamFactory(league=stage.league), status="pending"
    )
    return tournament, stage, run, {"tiles": {"1,1,0": {"scored_checkpoint": True}}, "LoPs": 0}


@pytest.mark.parametrize(
    ("make_run", "judge_name"),
    [(_line_run, "stage_run_judge_line"), (_maze_run, "stage_run_judge_maze")],
)
@pytest.mark.parametrize(("on_missing", "scored"), [("block", False), ("warn", True)])
def test_line_and_maze_judge_posts_follow_the_inspection_gate(
    client, make_run, judge_name, on_missing, scored
):
    """Blocked: the judge POST writes nothing; warn-only: it scores (simulation: above)."""
    tournament, stage, run, payload = make_run(on_missing)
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
    assert resp.status_code == 302
    run.refresh_from_db()
    if scored:
        assert run.status == RescueRun.Status.SCORED
        assert run.score > 0
    else:
        assert (run.status, run.score, run.raw_score) == (RescueRun.Status.PENDING, 0, 0)
        assert "cannot play" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


def test_run_edit_saves_a_schedule_only_form_when_blocked(client):
    """A request without the status and result fields (the locked form disables the results)
    still saves the rest."""
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    data = _edit_data(run, comment="moved")
    for name in ("status", "score", "time_seconds", "adjustment"):
        del data[name]
    resp, _ = _edit(client, tournament, stage, run, data)
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.comment == "moved"
    assert (run.score, run.status) == (0, RescueRun.Status.PENDING)


def test_run_overview_does_not_query_per_run(client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    tournament, stage, _team, _run = _setup("block")
    _host(client, tournament)
    url = reverse(
        "rescue:stage_runs",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(url).status_code == 200
        return len(queries)

    few = count()
    for _ in range(6):
        _simulation_run(stage, team=TeamFactory(league=stage.league))
    assert count() == few


def test_the_inspections_tab_queries_do_not_grow_with_the_teams_rescue():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from inspection import status
    from inspection.tests.factories import InspectionPointFactory

    tournament, stage, _team, _run = _setup(mode="once")
    league = stage.league
    InspectionPointFactory(league=league, name="Before each run", moment="before_each")
    now = timezone.now()

    def add_teams(count):
        for _ in range(count):
            team = TeamFactory(league=league)
            _simulation_run(stage, team=team, status=RescueRun.Status.PENDING)

    def queries():
        with CaptureQueriesContext(connection) as ctx:
            rows = status.rows(tournament, [league], now=now)
        return len(ctx), rows

    add_teams(2)
    few, rows = queries()
    assert len({r.team.pk for r in rows}) == 3
    add_teams(8)
    many, rows = queries()
    assert len({r.team.pk for r in rows}) == 11
    assert many == few


def test_run_edit_refuses_scoring_a_blocked_team_assigned_in_the_same_post(client):
    """The gate asks about the team the form saves, not only the run's current team."""
    tournament, stage, team, run = _setup("block")
    run.team = None
    run.save()
    _host(client, tournament)
    resp, _ = _edit(
        client, tournament, stage, run, _edit_data(run, team=team.pk, score=50, status="scored")
    )
    assert resp.status_code == 400
    assert "cannot play" in resp.content.decode()
    run.refresh_from_db()
    assert (run.team_id, run.score, run.status) == (None, 0, RescueRun.Status.PENDING)
    # Assigning the team alone is a schedule edit and still saves.
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, team=team.pk))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.team_id == team.pk


def test_run_edit_cancels_a_blocked_run(client):
    """A no-show is cancelled without an inspection; its result still cannot change."""
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    resp, url = _edit(client, tournament, stage, run, _edit_data(run, status="cancelled", score=5))
    assert resp.status_code == 400
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    html = client.get(url).content.decode()
    status_select = html.split('name="status"')[1].split("</select>")[0]
    assert 'value="cancelled"' in status_select and 'value="scored"' not in status_select
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, status="cancelled"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.CANCELLED, 0)


def test_run_edit_gates_a_cancelled_run_that_is_scored_again(client):
    """Cancelling skips the gate; giving the run a result again does not."""
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, status="cancelled"))
    assert resp.status_code == 302
    run.refresh_from_db()
    resp, _ = _edit(client, tournament, stage, run, _edit_data(run, status="scored", score=50))
    assert resp.status_code == 400
    assert "cannot play" in resp.content.decode()
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.CANCELLED, 0)


def test_run_edit_gates_the_day_a_run_is_moved_to(client):
    """A daily inspection counts for its own day: moving a run to another day in the same POST
    as its score asks about that day."""
    from inspection.service import tournament_today

    tournament, stage, team, run = _setup("block", mode="daily")
    today = tournament_today(tournament)
    tomorrow = today + datetime.timedelta(days=1)
    InspectionFactory(robot=RobotFactory(team=team, number=1), inspection_date=today)
    _host(client, tournament)
    moved = _edit_data(run, start_time=f"{tomorrow}T12:00", status="scored", score=50)
    resp, _ = _edit(client, tournament, stage, run, moved)
    assert resp.status_code == 400
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.PENDING, 0)
    same_day = _edit_data(run, start_time=f"{today}T12:00", status="scored", score=50)
    resp, _ = _edit(client, tournament, stage, run, same_day)
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_run_edit_moves_a_blocked_run_to_a_cleared_team_from_the_locked_form(client):
    """The locked form omits its disabled result fields; giving the run to a cleared team keeps
    the run's values instead of refusing the missing fields."""
    tournament, stage, _team, run = _setup("block")
    cleared = TeamFactory(league=stage.league)
    InspectionFactory(robot=RobotFactory(team=cleared, number=1), occasion=KIND.key(run))
    _host(client, tournament)
    data = _edit_data(run, team=cleared.pk)
    for name in ("score", "time_seconds", "adjustment"):
        del data[name]
    resp, _ = _edit(client, tournament, stage, run, data)
    assert resp.status_code == 302
    run.refresh_from_db()
    assert (run.team_id, run.score, run.status) == (cleared.pk, 0, RescueRun.Status.PENDING)


def test_run_edit_reopens_a_cancelled_run_while_blocked(client):
    """Back to Pending is a schedule edit; a result still needs the inspection."""
    tournament, stage, _team, run = _setup("block")
    _host(client, tournament)
    _edit(client, tournament, stage, run, _edit_data(run, status="cancelled"))
    run.refresh_from_db()
    resp, url = _edit(client, tournament, stage, run, _edit_data(run, status="pending"))
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    html = client.get(url).content.decode()
    status_select = html.split('name="status"')[1].split("</select>")[0]
    assert 'value="ready"' in status_select and 'value="scored"' not in status_select


def test_run_edit_gates_a_cleared_start_time_as_today(client):
    """A POST without a start time saves the run unscheduled, which counts as today."""
    from inspection.service import tournament_today

    tournament, stage, team, run = _setup("block", mode="daily")
    yesterday = tournament_today(tournament) - datetime.timedelta(days=1)
    run.start_time = timezone.now() - datetime.timedelta(days=1)
    run.save()
    InspectionFactory(robot=RobotFactory(team=team, number=1), inspection_date=yesterday)
    _host(client, tournament)
    data = _edit_data(run, status="scored", score=50)
    del data["start_time"]
    resp, _ = _edit(client, tournament, stage, run, data)
    assert resp.status_code == 400
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.PENDING, 0)


@pytest.mark.parametrize("earlier_pass", [False, True])
def test_an_open_conditional_recorded_after_the_runs_day_still_blocks(earlier_pass):
    """A run left over from yesterday, inspected today as Conditional: its open conditions block
    the run like a same-day record's would, and confirming them clears that record."""
    from inspection.service import tournament_today

    tournament, _stage, team, run = _setup("block")
    run.start_time = timezone.now() - datetime.timedelta(days=1)
    run.save()
    robot = RobotFactory(team=team, number=1)
    today = tournament_today(tournament)
    if earlier_pass:
        InspectionFactory(robot=robot, inspection_date=today - datetime.timedelta(days=2))
    inspection = InspectionFactory(
        robot=robot, occasion=KIND.key(run), inspection_date=today, result="conditional"
    )
    condition = InspectionCondition.objects.create(inspection=inspection, text="Tape the battery")
    [block] = KIND.block(run)
    assert block.blocked
    assert block.robots[0].inspection == inspection
    assert [c.pk for c in block.robots[0].open_conditions] == [condition.pk]
    user = _member(tournament, TournamentMembership.Role.HOST)
    assert KIND.confirm_conditions(run, [condition.pk], user=user, via="web") == 1
    inspection.refresh_from_db()
    assert inspection.cleared_at is not None
    assert KIND.block(run) == []


def test_a_pass_recorded_after_the_runs_day_replaces_an_older_open_conditional():
    """The run's own record, made today for a run left over from yesterday, is newer than an
    open Conditional from before: a Pass replaces it, as it would on the run's day."""
    from inspection.service import tournament_today

    tournament, _stage, team, run = _setup("block")
    run.start_time = timezone.now() - datetime.timedelta(days=1)
    run.save()
    robot = RobotFactory(team=team, number=1)
    today = tournament_today(tournament)
    old = InspectionFactory(
        robot=robot, inspection_date=today - datetime.timedelta(days=2), result="conditional"
    )
    InspectionCondition.objects.create(inspection=old, text="Tape the battery")
    InspectionFactory(robot=robot, occasion=KIND.key(run), inspection_date=today)
    assert KIND.block(run) == []


def test_a_newer_plain_pass_replaces_the_runs_older_open_conditional():
    """Whichever is newer decides: a plain Pass recorded after the run's Conditional replaces
    it, as a newer inspection replaces any open Conditional."""
    _tournament, _stage, team, run = _setup("block")
    robot = RobotFactory(team=team, number=1)
    conditional = InspectionFactory(robot=robot, occasion=KIND.key(run), result="conditional")
    InspectionCondition.objects.create(inspection=conditional, text="Tape the battery")
    assert KIND.block(run)[0].robots[0].needs == ("conditions",)
    InspectionFactory(robot=robot, inspection_date=conditional.inspection_date)  # newer pk
    assert all("conditions" not in r.needs for b in KIND.block(run) for r in b.robots)
