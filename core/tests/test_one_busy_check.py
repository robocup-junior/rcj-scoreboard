"""One busy check (#701): moving a match, a run or a calendar item asks ``core.calendar.busy``
who and what is busy, so the three drag paths agree on a person and on a cancelled match."""

import datetime
import json

import pytest

from core.calendar.busy import holds
from core.models import TeamEvent
from core.team_events.models import TeamEventUser
from core.tests.factories import TeamFactory, UserFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.tests.views_helpers import _run_stage
from soccer.models import LeagueScheduleOverrides, Match
from soccer.schedule.timing import effective_match_duration
from soccer.tests.calendar_moves_helpers import api, move_payload, post
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(tournament, league, stage):
    """Jo is a referee (with her account), a judge and calendar item staff at once: she
    referees M at 09:00 on Table 1, judges Ann's run at 11:05 on Line 1 and staffs the
    Briefing at 13:10."""
    slot_25(tournament)
    w = type("W", (), {})()
    w.t = tournament
    w.table = open_field(tournament, name="Table 1", end=datetime.time(18))
    w.line = RescueFieldFactory(tournament=tournament, name="Line 1")
    run_stage = _run_stage(tournament)
    w.jo = UserFactory(first_name="Jo", last_name="Judge")
    w.ref = eligible_referee(league, ends_at=at(tournament, 18))
    w.ref.person.user = w.jo
    w.ref.person.save()
    w.match = scheduled_match(stage, start=at(tournament, 9), field=w.table)
    MatchRefereeFactory(match=w.match, referee=w.ref)
    ann = TeamFactory(league=run_stage.league, name="Ann")
    w.run = RescueRunFactory(
        stage=run_stage, team=ann, field=w.line, start_time=at(tournament, 11, 5)
    )
    RunPerson.objects.create(run=w.run, user=w.jo, role="rescue.judge")
    w.item = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        kind="briefing",
        starts_at=at(tournament, 13, 10),
        ends_at=at(tournament, 13, 40),
    )
    TeamEventUser.objects.create(teamevent=w.item, user=w.jo, role="")
    return w


def move_match(client, w, match, hhmm, field):
    return post(client, api("calendar_move", w.t), move_payload(w, match, hhmm, field))


def move_run(client, w, hhmm, field):
    w.run.refresh_from_db()
    payload = {
        "kind": "run",
        "id": w.run.pk,
        "version": w.run.version,
        "start": f"{w.t.start_date.isoformat()}T{hhmm}",
        "table": field.pk,
    }
    return client.post(
        api("calendar_move", w.t), json.dumps(payload), content_type="application/json"
    )


def move_item(client, w, item, hhmm):
    payload = {"event": item.pk, "start": f"{w.t.start_date.isoformat()}T{hhmm}"}
    return post(client, api("calendar_event_move", w.t), payload)


def assert_warns(response, text):
    assert response.status_code == 409, response.content
    lines = response.json()["warnings"]
    assert any(text in line for line in lines), lines


def test_a_referee_who_judges_and_staffs_is_busy_in_every_drag_path(host_client, w):
    run = f"run {w.run.reference} (Ann)"
    # The match onto her run, then onto her calendar item.
    assert_warns(move_match(host_client, w, w.match, "11:05", w.table), f"runs {run}")
    assert_warns(move_match(host_client, w, w.match, "13:10", w.table), "runs Briefing")
    # The run onto her match, then onto her calendar item.
    assert_warns(move_run(host_client, w, "09:00", w.line), f"Jo Judge referees {w.match.code}")
    assert_warns(
        move_run(host_client, w, "13:10", w.line), "Jo Judge is in the calendar item Briefing"
    )
    # The calendar item onto her match, then onto her run.
    assert_warns(move_item(host_client, w, w.item, "09:00"), f"referees {w.match.code} at")
    assert_warns(move_item(host_client, w, w.item, "11:05"), f"is on {run} at")


def test_a_calendar_item_sees_a_team_match_of_any_length(host_client, w, stage):
    """``holds`` looked back only a day for a match's start; it now finds a match by its end,
    so one that began two days earlier and still runs is in the way."""
    table = open_field(w.t, name="Table 2", end=datetime.time(18))
    long = scheduled_match(
        stage,
        start=at(w.t, 9) - datetime.timedelta(days=2),
        field=table,
        duration=datetime.timedelta(days=2, hours=4),
    )
    assert_warns(move_item(host_client, w, w.item, "12:30"), f"plays {long.code} at")


@pytest.mark.parametrize(
    "own, override",
    [(40, 35), (None, 35), (None, None)],
    ids=["match duration", "league override", "tournament default"],
)
def test_holds_end_a_match_where_effective_match_duration_does(w, own, override):
    """The query finds a hold by its end, so it must compute the same end as the model. The
    tournament default is 30 minutes here, so each case gets a different length."""
    template = w.t.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=30)
    template.save()
    LeagueScheduleOverrides.objects.create(
        league=w.match.stage.league,
        match_duration=override and datetime.timedelta(minutes=override),
    )
    w.match.duration = own and datetime.timedelta(minutes=own)
    w.match.save()
    match = Match.objects.select_related("stage__league").get(pk=w.match.pk)
    held = {hold.kind: hold for hold in holds(w.t, location_ids=[w.table.pk])}
    assert held["match"].end == match.scheduled_start + effective_match_duration(match)


@pytest.mark.parametrize(
    "slot, limit",
    [(12, None), (None, 900), (None, 300), (None, None)],
    ids=["round slot", "limit above MIN_LENGTH", "limit below MIN_LENGTH", "no limit"],
)
def test_holds_end_a_run_where_its_length_does(w, slot, limit):
    """A hold ends where ``length`` does: the round's slot, else the stage rules' time limit."""
    for node in w.run.stage.rescue_rules.rule_set.definition["nodes"]:
        if node["type"] == "time":
            node["settings"]["limit"] = limit
    w.run.stage.rescue_rules.rule_set.save()
    w.run.round = slot and RescueRoundFactory(stage=w.run.stage, slot_minutes=slot)
    w.run.save()
    run = RescueRun.objects.select_related("round").get(pk=w.run.pk)
    held = {hold.kind: hold for hold in holds(w.t, location_ids=[w.line.pk])}
    assert held["run"].end == run.start_time + run.length


@pytest.mark.parametrize("slot", [12, None], ids=["round slot", "no round"])
def test_a_run_that_ended_before_the_window_holds_nothing_in_it(w, slot):
    w.run.round = slot and RescueRoundFactory(stage=w.run.stage, slot_minutes=slot)
    w.run.save()
    run = RescueRun.objects.select_related("round").get(pk=w.run.pk)
    end = run.start_time + run.length
    kinds = lambda start: {h.kind for h in holds(w.t, start, location_ids=[w.line.pk])}  # noqa: E731
    assert "run" in kinds(end - datetime.timedelta(minutes=1))
    assert "run" not in kinds(end)


@pytest.mark.parametrize(
    "status, busy",
    [
        (Match.Status.SCHEDULED, True),
        (Match.Status.CANCELLED, False),
        (Match.Status.WITHDRAWN_FORFEIT, False),
    ],
)
def test_a_cancelled_or_withdrawn_match_holds_nothing(w, stage, status, busy):
    """All three drag paths ask ``holds`` (the referee test above), so the rule is checked once
    here."""
    match = scheduled_match(stage, start=at(w.t, 10, 15), field=w.table)
    with unlogged_writes("test setup: the state a result entry or a withdrawal leaves"):
        Match.objects.filter(pk=match.pk).update(status=status)
    held = holds(w.t, at(w.t, 10, 15), at(w.t, 10, 40), location_ids=[w.table.pk])
    assert [hold.pk for hold in held] == ([match.pk] if busy else [])
