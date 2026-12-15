"""One busy check (#701): moving a match, a run or a calendar item asks ``core.calendar.busy``
who and what is busy, so the three drag paths agree on a person and on a cancelled match."""

import datetime
import json

import pytest

from core.models import TeamEvent
from core.team_events.models import TeamEventUser
from core.tests.factories import TeamFactory, UserFactory
from rescue.models import RunPerson
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.models import Match
from soccer.tests.calendar_moves_helpers import api, marks, minutes, move_payload, post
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
    run = f"run {w.run.pk} (Ann)"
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


def test_a_calendar_item_sees_a_team_match_longer_than_three_hours(host_client, w, stage):
    """Calendar items looked only 3 hours back for a team's matches; the match and run checks
    use the exact length, and so do calendar items now."""
    table = open_field(w.t, name="Table 2", end=datetime.time(18))
    long = scheduled_match(
        stage, start=at(w.t, 9), field=table, duration=datetime.timedelta(hours=4)
    )
    assert_warns(move_item(host_client, w, w.item, "12:30"), f"plays {long.code} at 09:00-13:00")


STATUSES = [Match.Status.SCHEDULED, Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT]


def blocker(w, stage, field, status):
    """A match at 10:15 on ``field`` that Jo referees, then given ``status`` (as a result entry
    or a withdrawal leaves it)."""
    match = scheduled_match(stage, start=at(w.t, 10, 15), field=field)
    MatchRefereeFactory(match=match, referee=w.ref)
    with unlogged_writes("test setup: the state a result entry or a withdrawal leaves"):
        Match.objects.filter(pk=match.pk).update(status=status)
    return match


@pytest.mark.parametrize("status", STATUSES)
def test_a_cancelled_or_withdrawn_match_frees_its_table_for_a_match(host_client, w, stage, status):
    blocker(w, stage, w.table, status)
    busy = status == Match.Status.SCHEDULED
    _data, painted = marks(host_client, w, w.match)
    assert ((w.table.pk, minutes(10, 15)) in painted) is busy
    moved = move_match(host_client, w, w.match, "10:15", w.table)
    assert (moved.status_code == 200) is not busy, moved.content


@pytest.mark.parametrize("status", STATUSES)
def test_a_cancelled_or_withdrawn_match_frees_its_table_for_a_run(host_client, w, stage, status):
    """A match on a rescue field (one whose group changed after it was placed) holds it."""
    held = blocker(w, stage, w.line, status)
    moved = move_run(host_client, w, "10:15", w.line)
    if status == Match.Status.SCHEDULED:
        assert_warns(moved, f"Line 1 already has {held.code} at")
        assert_warns(moved, f"Jo Judge referees {held.code} then")
    else:
        assert moved.status_code == 200, moved.content


@pytest.mark.parametrize("status", STATUSES)
def test_a_cancelled_or_withdrawn_match_frees_its_table_for_a_calendar_item(
    host_client, w, stage, status
):
    held = blocker(w, stage, w.table, status)
    w.item.fields.set([w.table])
    moved = move_item(host_client, w, w.item, "10:15")
    if status == Match.Status.SCHEDULED:
        assert_warns(moved, f"Table 1 is used by {held.code} at")
        assert_warns(moved, f"referees {held.code} at")
    else:
        assert moved.status_code == 200, moved.content
