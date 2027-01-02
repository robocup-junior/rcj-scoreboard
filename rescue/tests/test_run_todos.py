"""The to-dos about Rescue runs that need a decision (``rescue.run_todos``)."""

from datetime import datetime, time, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import ReminderRule, Stage, TodoDismissal, tournament_tz
from core.scopes import StaffSnapshot
from core.setup.todo import State, TodoContext, league_todo
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory, add_staff
from rescue import run_todos as todos
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescuePublishedRound, RescueRun, RunPerson
from rescue.publishing import set_overall_published
from rescue.rules.service import rule_set_for
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)

pytestmark = pytest.mark.django_db

Status = RescueRun.Status


@pytest.fixture
def league(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="RL", name="Line", league_type="rescue")
    provision_rescue_league(league, "line")
    return league


@pytest.fixture
def stage(league):
    stage = league.stages.get(name="Main competition")
    stage.status = Stage.Status.OPEN
    stage.save()
    return stage


@pytest.fixture
def day(tournament):
    """``day(10, 30)``: 10:30 on the first day."""

    def at(hour, minute=0, days=0):
        date = tournament.start_date + timedelta(days=days)
        return datetime.combine(date, time(hour, minute), tzinfo=tournament_tz(tournament))

    return at


@pytest.fixture
def add_run(stage, day):
    """A run without a problem: a ready map, a team, a field of its own and a judge."""
    ready = RescueMapFactory(stage=stage, name="Course", is_finished=True)

    def add(hour=10, minute=0, *, judge=True, **more):
        if "team" not in more:
            more["team"] = TeamFactory(league=stage.league)
        more.setdefault("map", ready)
        run = RescueRunFactory(stage=stage, start_time=day(hour, minute), **more)
        if judge:
            user = add_staff(stage.league.tournament, "rescue.judge") if judge is True else judge
            RunPerson.objects.create(run=run, user=user)
        return run

    return add


def _all(league, now):
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=now, leagues=[league]
    )
    return league_todo(league, ctx=ctx)


@pytest.fixture
def find(league, day):
    """``find(step)``: the league's open line of that kind, or None. The clock says 9:00."""

    def one(step, now=None):
        found = [i for i in _all(league, now or day(9)) if i.step == step]
        assert len(found) <= 1
        return next((i for i in found if i.state == State.OPEN), None)

    return one


def _set(row, **values):
    for name, value in values.items():
        setattr(row, name, value)
    row.save()


def _change_rules(stage, notes="changed"):
    rules = rule_set_for(stage)
    rules.definition = {**rules.definition, "notes": notes}
    rules.save()


def test_runs_in_order_give_no_line(add_run, league, day):
    add_run()
    add_run(11)
    steps = {i.step for i in _all(league, day(9)) if i.step.startswith("rescue_")}
    assert steps == set()


def test_runs_without_a_judge_are_one_line_for_the_hours_ahead(add_run, find, day, league):
    first = add_run(10, judge=False)
    later = add_run(20, judge=False)
    item = find(todos.NO_JUDGE)
    assert item.title == f"Run {first.reference} has no judge"
    assert item.due == first.start_time
    assert item.url.endswith(f"/{first.pk}/")
    ReminderRule.objects.create(
        tournament=league.tournament, category=f"todo.{todos.NO_JUDGE}", reminders=[{"before": 720}]
    )
    item = find(todos.NO_JUDGE)
    assert item.title == "2 runs of RL have no judge"
    assert item.url.endswith("?judge=none&once=1#runs")
    # Once it has started, "Score the runs" asks for it.
    assert find(todos.NO_JUDGE, day(10, 1)).url.endswith(f"/{later.pk}/")


def test_a_dismissed_line_comes_back_with_another_run(add_run, find, league):
    add_run(10, judge=False)
    for key in find(todos.NO_JUDGE).covers:
        TodoDismissal.objects.create(tournament=league.tournament, key=key)
    assert find(todos.NO_JUDGE) is None
    add_run(11, judge=False)
    assert find(todos.NO_JUDGE).title == "2 runs of RL have no judge"


def test_a_judge_without_the_role_is_named_unless_they_enter_results(add_run, find, tournament):
    lost = UserFactory(first_name="Ada", last_name="King")
    add_run(10, judge=lost)
    add_run(12, judge=lost)
    add_run(13, judge=add_staff(tournament, "rescue.committee"))
    assert find(todos.JUDGE_ROLE).title == "Ada King cannot enter the result of 2 runs any more"


def test_runs_on_a_map_that_is_not_ready(add_run, find, stage, day):
    draft = RescueMapFactory(stage=stage, name="Bridge")
    add_run(10, map=draft)
    add_run(11, map=draft)
    item = find(todos.MAP_NOT_READY)
    assert item.title == "Bridge is not marked ready"
    assert item.hint.startswith("2 runs on it start soon, the first at 10:00")
    assert find(todos.MAP_NOT_READY, day(9, days=-1)) is None


def test_runs_of_a_draft_stage(add_run, find, stage, day):
    add_run()
    assert find(todos.DRAFT_STAGE) is None
    _set(stage, status=Stage.Status.DRAFT)
    assert find(todos.DRAFT_STAGE).title == "Main competition (RL) is still a draft"
    assert find(todos.DRAFT_STAGE, day(9, days=-1)) is None


def test_two_runs_at_once_and_a_run_outside_the_days(add_run, find, stage, day):
    field = RescueFieldFactory(tournament=stage.league.tournament, name="Field A")
    first = add_run(10, field=field)
    add_run(10, 5, field=field)
    item = find(todos.CLASH)
    assert item.title == "2 runs of RL have a problem on the schedule"
    assert f"Run {first.reference}: Field A already has" in item.hint
    # Moved out of the other's way, but behind the last day.
    first.start_time = day(10, days=40)
    first.save()
    item = find(todos.CLASH)
    assert item.title == "1 run of RL has a problem on the schedule"
    assert "tournament's dates" in item.hint
    assert not [i for i in _all(stage.league, day(9, days=41)) if i.step == todos.CLASH]


def test_a_dismissed_clash_stays_away_until_something_else_is_in_the_way(add_run, find, stage, day):
    field = RescueFieldFactory(tournament=stage.league.tournament, name="Field A")
    first = add_run(10, field=field)
    add_run(10, 5, field=field)
    for key in find(todos.CLASH).covers:
        TodoDismissal.objects.create(tournament=stage.league.tournament, key=key)
    _set(first.team, name="Renamed")
    assert find(todos.CLASH) is None
    assert find(todos.CLASH, day(10, 1)) is None  # the first one has started
    add_run(10, 8, field=field)
    assert find(todos.CLASH) is not None


def test_runs_without_a_time_and_teams_without_a_run(add_run, find, stage, day):
    first, second = (RescueRoundFactory(stage=stage, name=name) for name in ("R1", "R2"))
    alpha = TeamFactory(league=stage.league, name="Alpha")
    beta = TeamFactory(league=stage.league, name="Beta")
    add_run(10, round=first, team=alpha)
    add_run(11, round=first, team=beta)
    late = add_run(12, round=second, team=alpha)
    assert find(todos.MISSING_RUNS, day(9, days=-10)) is None
    item = find(todos.MISSING_RUNS)
    assert item.hint.startswith("Beta has no run in R2.")
    assert not item.required
    _set(late, start_time=None)
    assert find(todos.MISSING_RUNS).hint.startswith("1 run has no time; Beta has no run in R2.")
    # A round that is over is not completed any more.
    _set(late, status=Status.SCORED)
    assert find(todos.MISSING_RUNS) is None


def test_runs_scored_with_older_rules(add_run, find, stage):
    version = rule_set_for(stage).current_version()
    log = {"earned": {"score": 50, "time_seconds": 60}}
    scored = {"rule_version": version, "judge_log": log, "score": 50, "time_seconds": 60}
    add_run(8, status=Status.SCORED, **scored)
    add_run(8, 20, status=Status.SIGNED, **scored)
    add_run(8, 40, status=Status.SCORED, **{**scored, "score": 70})  # corrected by hand
    assert find(todos.OLD_RULES) is None
    _change_rules(stage)
    item = find(todos.OLD_RULES)
    assert item.title == "1 run of RL was scored with older rules"
    for key in item.covers:
        TodoDismissal.objects.create(tournament=stage.league.tournament, key=key)
    assert find(todos.OLD_RULES) is None
    _change_rules(stage, "changed again")
    assert find(todos.OLD_RULES) is not None


def test_a_scored_round_that_is_not_public(add_run, find, stage):
    round_ = RescueRoundFactory(stage=stage, name="R1")
    add_run(8, round=round_, status=Status.SCORED)
    last = add_run(9, round=round_)
    assert find(todos.UNPUBLISHED) is None
    _set(last, status=Status.NO_SHOW)
    item = find(todos.UNPUBLISHED)
    assert item.title == "R1 of RL is not public"
    assert not item.required
    RescuePublishedRound.objects.create(stage=stage, round=round_)
    assert find(todos.UNPUBLISHED) is None


def test_the_ranking_is_to_be_published_once_every_run_has_a_score(add_run, stage, day, league):
    def ranking():
        [item] = [i for i in _all(league, day(12)) if i.step == "final_ranking"]
        return item

    add_run(17, team=None)  # a slot without a team
    assert not ranking().ready
    add_run(10, status=Status.SCORED)
    later = add_run(16)
    assert not ranking().ready  # a run is still to come
    _set(later, status=Status.SCORED)
    item = ranking()
    assert item.ready and item.state == State.OPEN
    assert item.url == (
        reverse("rescue:ranking_overall", kwargs={"slug": league.tournament.slug})
        + f"?league={league.pk}&once=1"
    )
    set_overall_published(league, True)
    assert ranking().state == State.DONE


def test_more_runs_cost_no_more_queries(add_run, league, day):
    def queries():
        with CaptureQueriesContext(
            connection,
        ) as found:
            _all(league, day(9))
        return len(found)

    judge = add_staff(league.tournament, "rescue.judge")
    add_run(10, judge=judge)
    add_run(11, judge=False)
    before = queries()
    for minute in range(0, 50, 10):
        add_run(12, minute, judge=judge)
        add_run(13, minute, judge=False)
    assert queries() == before
