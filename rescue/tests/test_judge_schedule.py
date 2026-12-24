"""A Rescue judge's runs (``rescue.judge.schedule``) and the tabs of My schedule (D113)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage
from core.people.seats import JUDGE
from core.tests.factories import TournamentFactory, UserFactory
from rescue.judge import schedule
from rescue.judge.models import RunSignature
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

NOW = timezone.now().replace(microsecond=0)


def minutes(n):
    return NOW + datetime.timedelta(minutes=n)


def open_stage(tournament):
    stage = _run_stage(tournament)
    stage.status = Stage.Status.OPEN
    stage.save()
    return stage


def judge_of(tournament):
    user = UserFactory()
    give_permission(user, tournament, JUDGE)
    return user


def seat(run, user, role=JUDGE):
    RunPerson.objects.create(run=run, user=user, role=role)
    return run


def run_at(stage, user, offset=0, **fields):
    start = None if offset is None else minutes(offset)
    return seat(RescueRunFactory(stage=stage, start_time=start, **fields), user)


def names(rows):
    return [r.run.pk for r in rows]


def test_a_judge_gets_their_own_visible_runs_by_time(tournament):
    """Never another judge's or tournament's; unpublished ones only with the right to edit."""
    stage = open_stage(tournament)
    me, other = judge_of(tournament), judge_of(tournament)
    later = run_at(stage, me, 60)
    sooner = run_at(stage, me, 10)
    seat(RescueRunFactory(stage=stage, start_time=minutes(30)), other)
    seat(RescueRunFactory(stage=stage, start_time=minutes(40)), me, role="rescue.helper")
    elsewhere = open_stage(TournamentFactory())
    seat(RescueRunFactory(stage=elsewhere, start_time=minutes(5)), me)

    assert names(schedule.runs_of(me, tournament)) == [sooner.pk, later.pk]

    RunPerson.objects.filter(user=me).delete()
    drafting = _run_stage(tournament, league=stage.league)  # a draft stage of the same league
    placed = run_at(stage, me, 10)
    unplaced = run_at(stage, me, None)
    in_draft = run_at(drafting, me, 20)

    assert names(schedule.runs_of(me, tournament)) == [placed.pk]
    editing = schedule.runs_of(me, tournament, editable_leagues={stage.league_id})
    assert names(editing) == [placed.pk, in_draft.pk, unplaced.pk]  # unscheduled last


def test_the_status_pill_and_action_follow_the_run_and_the_captains_signature(tournament):
    stage = open_stage(tournament)
    me = judge_of(tournament)
    runs = {
        status: run_at(stage, me, i, status=status)
        for i, status in enumerate(RescueRun.Status.values)
    }
    run_at(stage, me, 90)  # a second run not started: only the first is Next up
    RunSignature.objects.create(
        run=runs["signed"], role="captain", signed_at=NOW, agrees=False, comment="No"
    )
    RunSignature.objects.create(run=runs["scored"], role="captain", signed_at=NOW, agrees=True)

    listed = schedule.runs_of(me, tournament)
    assert listed[-1].pill == "Not started"
    rows = {r.run.status: r for r in listed[:-1]}

    assert {s: (r.pill, r.action, r.disputed) for s, r in rows.items()} == {
        "pending": ("Next up", "Score", False),
        "running": ("Running", "Continue", False),
        "scored": ("Scored", "View", False),
        "signed": ("Signed", "View", True),
        "no_show": ("No show", "View", False),
    }
    assert [r.run.status for r in schedule.matching(list(rows.values()), "todo")] == [
        "pending",
        "running",
    ]
    assert len(schedule.matching(list(rows.values()), "done")) == 3


# --- My schedule: tabs by role ------------------------------------------------------------------


def my_schedule(client, user, tournament, **query):
    client.force_login(user)
    return client.get(reverse("tournament:my_matches", kwargs={"slug": tournament.slug}), query)


def test_my_schedule_tabs_follow_the_role(client, tournament):
    """Judge: Rescue runs; referee: Soccer; both: two tabs, Soccer first."""
    stage = open_stage(tournament)
    me = judge_of(tournament)
    mine = run_at(stage, me, 10)
    scored = run_at(stage, me, 20, status=RescueRun.Status.SCORED)

    response = my_schedule(client, me, tournament)

    assert response.status_code == 200
    assert response.context["tab"] == "rescue"
    assert "tabs" not in response.context
    assert names(response.context["rescue_rows"]) == [mine.pk]  # To do, not the scored run
    everything = my_schedule(client, me, tournament, show="all")
    assert names(everything.context["rescue_rows"]) == [mine.pk, scored.pk]

    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)

    response = my_schedule(client, user, tournament, tab="rescue")  # not theirs: the soccer tab

    assert response.status_code == 200
    assert response.context["tab"] == "soccer"
    assert "tabs" not in response.context
    assert "upcoming" in response.context

    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    give_permission(user, tournament, JUDGE)
    mine = run_at(stage, user, 10)

    soccer = my_schedule(client, user, tournament)
    rescue = my_schedule(client, user, tournament, tab="rescue")

    assert [(t["label"], t["active"]) for t in soccer.context["tabs"]] == [
        ("Soccer matches", True),
        ("Rescue runs", False),
    ]
    assert "upcoming" in soccer.context and "rescue_rows" not in soccer.context
    assert rescue.context["tab"] == "rescue"
    assert names(rescue.context["rescue_rows"]) == [mine.pk]
    assert "upcoming" not in rescue.context
