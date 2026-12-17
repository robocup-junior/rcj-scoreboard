"""Runs are movable on the calendar (#553, replacing D-RES-03-1): the move, unplace and shift
endpoints with ``kind: "run"``, the page data that shows the result, and the audit log."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.calendar.page import build_calendar_data
from core.mixins import staff_snapshot
from core.models import TeamEvent
from core.team_events.models import TeamEventUser
from core.tests.factories import FieldFactory, TeamFactory, UserFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league, _run_stage
from soccer.tests.scheduling_helpers import at, open_field
from tests.calendar_tokens import with_tokens

pytestmark = pytest.mark.django_db


def set_time_limit(stage, seconds):
    rules = stage.rescue_rules.rule_set
    for node in rules.definition["nodes"]:
        if node["type"] == "time":
            node["settings"]["limit"] = seconds
    rules.save()


def api(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def post(client, tournament, name, payload):
    return client.post(api(name, tournament), json.dumps(payload), content_type="application/json")


def move(client, run, field, hhmm, **extra):
    day = run.stage.league.tournament.start_date.isoformat()
    payload = {
        "kind": "run",
        "id": run.pk,
        "version": run.version,
        "start": f"{day}T{hhmm}",
        "table": field.pk,
        **extra,
    }
    return post(client, run.stage.league.tournament, "calendar_move", payload)


def shown(user, tournament, run):
    data = build_calendar_data(tournament, staff_snapshot(user, tournament))
    return next(
        m for m in data["matches"] + data["unplaced"] if m["kind"] == "run" and m["id"] == run.pk
    )


@pytest.fixture
def w(tournament):
    stage = _run_stage(tournament)
    w = type("W", (), {})()
    w.t, w.stage = tournament, stage
    w.f1 = RescueFieldFactory(tournament=tournament, name="Line 1")
    w.f2 = RescueFieldFactory(tournament=tournament, name="Line 2")
    w.ann, w.bob = (TeamFactory(league=stage.league, name=n) for n in ("Ann", "Bob"))
    w.run = RescueRunFactory(stage=stage, team=w.ann, field=w.f1, start_time=at(tournament, 9))
    w.other = RescueRunFactory(stage=stage, team=w.bob, field=w.f2, start_time=at(tournament, 10))
    return w


def test_a_run_moves_to_a_free_slot_on_another_field(host_client, host, w):
    assert shown(host, w.t, w.run)["edit"] is True
    r = move(host_client, w.run, w.f2, "11:00")
    assert r.status_code == 200, r.content
    assert r.json()["ok"] is True
    item = shown(host, w.t, w.run)
    assert (item["start"], item["table"]) == (11 * 60, w.f2.pk)
    assert item["token"] == item["version"] == w.run.version + 1
    entry = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(RescueRun), object_pk=str(w.run.pk)
    ).latest("timestamp")
    assert entry.actor == host
    assert {"start_time", "field"} <= set(entry.changes_dict)
    assert "version" not in entry.changes_dict


@pytest.mark.parametrize("where", ["soccer table", "room", "another league's rescue field"])
def test_a_run_is_refused_on_a_location_its_league_may_not_use(host_client, w, where):
    if where == "soccer table":
        target = open_field(w.t, name="Table 1")
    elif where == "room":
        target = FieldFactory(tournament=w.t, group="room", name="Room 1", short_name="Room 1")
    else:
        maze = _rescue_league(w.t, abbrev="RM", name="Rescue Maze")
        target = RescueFieldFactory(tournament=w.t, name="Maze 1")
        target.leagues.add(maze)
    r = move(host_client, w.run, target, "11:00")
    assert r.status_code == 400
    assert "not a rescue field" in r.json()["error"]
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f1, at(w.t, 9))


def test_a_field_busy_with_another_run_warns_then_saves_when_confirmed(host_client, w):
    r = move(host_client, w.run, w.f2, "10:05")
    assert r.status_code == 409
    body = r.json()
    assert body["needs_confirm"] is True and body["strong"] is False
    assert any("Line 2 already has run" in line for line in body["warnings"])
    w.run.refresh_from_db()
    assert w.run.field == w.f1
    r = move(host_client, w.run, w.f2, "10:05", confirm={"kinds": body["kinds"]})
    assert r.status_code == 200, r.content
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 10, 5))


def test_a_team_busy_with_its_other_run_names_that_run_and_field(host_client, w):
    second = RescueRunFactory(stage=w.stage, team=w.ann, field=w.f2, start_time=at(w.t, 11))
    r = move(host_client, w.run, w.f1, "11:05")
    assert r.status_code == 409
    expected = f"Ann already has run {second.reference} on Line 2."
    assert any(line.endswith(expected) for line in r.json()["warnings"])


def test_a_team_busy_in_a_calendar_item_warns(host_client, w):
    item = TeamEvent.objects.create(
        tournament=w.t,
        name="Interview",
        kind="interview",
        starts_at=at(w.t, 11),
        ends_at=at(w.t, 11, 30),
    )
    item.teams.add(w.ann)
    r = move(host_client, w.run, w.f1, "11:10")
    assert r.status_code == 409
    assert any("Ann is in the calendar item Interview" in x for x in r.json()["warnings"])


def test_a_double_booked_judge_warns(host_client, w):
    judge = UserFactory(first_name="Jo", last_name="Judge")
    RunPerson.objects.create(run=w.run, user=judge, role="rescue.judge")
    RunPerson.objects.create(run=w.other, user=judge, role="rescue.judge")
    # Field 1 at 10:00 is free, but Jo judges the other run on field 2 then.
    r = move(host_client, w.run, w.f1, "10:00")
    assert r.status_code == 409
    assert r.json()["warnings"] == [
        f"Run {w.run.reference}: Jo Judge is already on run {w.other.reference} (Bob) then."
    ]


def test_a_judge_seated_on_a_calendar_item_warns(host_client, w):
    judge = UserFactory(first_name="Jo", last_name="Judge")
    RunPerson.objects.create(run=w.run, user=judge, role="rescue.judge")
    item = TeamEvent.objects.create(
        tournament=w.t,
        name="Briefing",
        kind="briefing",
        starts_at=at(w.t, 11),
        ends_at=at(w.t, 12),
    )
    TeamEventUser.objects.create(teamevent=item, user=judge, role="")
    r = move(host_client, w.run, w.f1, "11:15")
    assert r.status_code == 409
    assert any("Jo Judge is in the calendar item Briefing" in x for x in r.json()["warnings"])


def test_a_played_run_needs_the_red_confirmation(host_client, w):
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    r = move(host_client, w.run, w.f1, "11:00")
    assert r.status_code == 409
    assert r.json()["strong"] is True
    r = move(host_client, w.run, w.f1, "11:00", confirm={"kinds": r.json()["kinds"]})
    assert r.status_code == 200
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 11)


def test_a_stale_version_is_a_409_with_the_fresh_state(host_client, w):
    old = w.run.version
    w.run.comment = "changed elsewhere"
    w.run.save()
    w.run.version = old
    r = move(host_client, w.run, w.f2, "11:00")
    assert r.status_code == 409
    assert r.json()["stale"] is True
    assert any(m["id"] == w.run.pk for m in r.json()["state"]["matches"] if m["kind"] == "run")
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_someone_without_schedule_edit_in_the_league_gets_403(client_for, w):
    r = move(client_for("soccer.committee"), w.run, w.f2, "11:00")
    assert r.status_code == 403
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_an_archived_tournament_refuses_with_423(host_client, w):
    w.t.is_archived = True
    w.t.save()
    assert move(host_client, w.run, w.f2, "11:00").status_code == 423
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_unplace_takes_the_start_away_and_the_run_waits_in_the_tray(host_client, host, w):
    r = post(
        host_client,
        w.t,
        "calendar_unplace",
        {"kind": "run", "id": w.run.pk, "version": w.run.version},
    )
    assert r.status_code == 200, r.content
    item = shown(host, w.t, w.run)
    assert (item["day"], item["table"]) == (None, None)
    w.run.refresh_from_db()
    assert (w.run.start_time, w.run.field) == (None, w.f1)


def test_selected_runs_shift_together_after_the_question(host_client, w):
    rows = [{"id": r.pk, "version": r.version} for r in (w.run, w.other)]
    payload = {"kind": "run", "runs": rows, "minutes": 30}
    preview = post(host_client, w.t, "calendar_shift", {**payload, "preview": True})
    assert preview.json()["levels"] == {str(w.run.pk): "ok", str(w.other.pk): "ok"}
    asked = post(host_client, w.t, "calendar_shift", payload)
    assert asked.status_code == 409 and asked.json()["shift"] is True
    done = post(
        host_client,
        w.t,
        "calendar_shift",
        {**payload, "confirm": {"shift": True, "token": asked.json()["token"]}},
    )
    assert done.status_code == 200, done.content
    starts = dict(RescueRun.objects.values_list("pk", "start_time"))
    assert starts == {w.run.pk: at(w.t, 9, 30), w.other.pk: at(w.t, 10, 30)}


@pytest.mark.parametrize("minutes", [10**15, -(10**15), 14 * 1440 + 5])
def test_a_shift_beyond_two_weeks_is_refused_and_nothing_moves(host_client, w, minutes):
    rows = [{"id": w.run.pk, "version": w.run.version}]
    r = post(host_client, w.t, "calendar_shift", {"kind": "run", "runs": rows, "minutes": minutes})
    assert r.status_code == 400
    assert "14 days" in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 9)


@pytest.mark.parametrize("length_from", ["round slot", "rules time limit, no round"])
def test_a_run_and_an_interview_side_by_side_warn_the_same_both_ways(host_client, w, length_from):
    """One run length everywhere (``RescueRun.length``): the round's slot, or with no round the
    rule set's time limit; either way 15 minutes here, so an interview at 10:12 clashes."""
    if length_from == "round slot":
        w.run.round = RescueRoundFactory(stage=w.run.stage, slot_minutes=15)
    else:
        set_time_limit(w.run.stage, 15 * 60)
    w.run.save()
    w.run.refresh_from_db()
    interview = TeamEvent.objects.create(
        tournament=w.t,
        name="Interview",
        kind="interview",
        starts_at=at(w.t, 10, 12),
        ends_at=at(w.t, 10, 30),
    )
    interview.teams.add(w.ann)
    # Moving the run to 10:00 on its field: Ann is still running at 10:12.
    r = move(host_client, w.run, w.f1, "10:00")
    assert r.status_code == 409
    assert any("Ann is in the calendar item Interview" in x for x in r.json()["warnings"])
    r = move(host_client, w.run, w.f1, "10:00", confirm={"kinds": r.json()["kinds"]})
    assert r.status_code == 200
    # Editing the interview: moving it away and back to 10:12 warns about the run too.
    url = api("calendar_event_move", w.t)
    day = w.t.start_date.isoformat()
    for start, status in (("13:00", 200), ("10:12", 409)):
        payload = with_tokens({"event": interview.pk, "start": f"{day}T{start}"}, host_client, url)
        r = host_client.post(url, json.dumps(payload), content_type="application/json")
        assert r.status_code == status, r.content
    assert r.json()["overlaps"]


@pytest.mark.parametrize(
    ("seat", "on", "warned", "not_warned"),
    [
        (False, "f2", "Line 2 is used by run {run} (Bob)", "is on run"),
        (True, "room", "jo@example.test is on run {run} (Bob)", "is used by run"),
        (False, "room", None, "run {run} (Bob)"),
    ],
)
def test_saving_an_item_warns_for_a_run_on_its_location_or_with_its_people(
    host_client, w, seat, on, warned, not_warned
):
    """The other direction of the run move's check: an item at 10:00-10:30 on Line 2 (where
    Bob's run is at 10:00) or seating Bob's run's judge warns before it saves; on a free room
    with nobody seated only Bob's own run is in the way (the item is for the league's teams)."""
    from core.tests.item_people_helpers import _add, _volunteer

    jo = _volunteer(w.t, "", "", "Interviewer")
    jo.user.email = "jo@example.test"
    jo.user.save()
    RunPerson.objects.create(run=w.other, user=jo.user)
    room = FieldFactory(tournament=w.t, group="room", name="Room 1", short_name="Room 1")
    location = w.f2 if on == "f2" else room
    # For the league's teams only: someone in the audience would count as busy too.
    people = [("interviewer", f"user:{jo.user_id}")] if seat else []
    key = "interview" if seat else "presentation"
    teams = [f"l:teams:{w.stage.league_id}"]
    r = _add(host_client, w.t, people, key=key, tables=[location.pk], audience=teams)
    assert r.status_code == 400
    text = r.content.decode()
    assert "Bob has a Rescue run at 10:00" in text
    if warned:
        assert warned.format(run=w.other.reference) in text
    assert not_warned.format(run=w.other.reference) not in text
    assert not TeamEvent.objects.exists()
    again = _add(
        host_client,
        w.t,
        people,
        key=key,
        tables=[location.pk],
        audience=teams,
        confirm_overlaps="1",
    )
    assert again.status_code == 302


def test_the_card_is_as_long_as_the_round_slot(host, w):
    w.run.round = RescueRoundFactory(stage=w.run.stage, slot_minutes=20)
    w.run.save()
    assert shown(host, w.t, w.run)["dur"] == 20


def _stale(run):
    """A run whose shown version is one behind: someone saved it since the page loaded."""
    shown_version = run.version
    run.comment = "changed elsewhere"
    run.save()
    run.version = shown_version
    return run


def test_a_stale_run_unplace_is_a_409_with_the_state(host_client, w):
    run = _stale(w.run)
    body = {"kind": "run", "id": run.pk, "version": run.version}
    r = post(host_client, w.t, "calendar_unplace", body)
    assert r.status_code == 409 and r.json()["stale"] and "state" in r.json()
    run.refresh_from_db()
    assert run.start_time == at(w.t, 9)


def test_a_stale_run_shift_is_a_409_with_the_state(host_client, w):
    run = _stale(w.run)
    body = {"kind": "run", "runs": [{"id": run.pk, "version": run.version}], "minutes": 30}
    r = post(host_client, w.t, "calendar_shift", body)
    assert r.status_code == 409 and r.json()["stale"] and "state" in r.json()
    run.refresh_from_db()
    assert run.start_time == at(w.t, 9)


def test_two_judges_on_one_calendar_item_are_both_named(host_client, w):
    jo = UserFactory(first_name="Jo", last_name="Judge")
    al = UserFactory(first_name="Al", last_name="Aide")
    RunPerson.objects.create(run=w.run, user=jo, role="rescue.judge")
    RunPerson.objects.create(run=w.run, user=al, role="rescue.judge")
    item = TeamEvent.objects.create(
        tournament=w.t,
        name="Briefing",
        kind="briefing",
        starts_at=at(w.t, 11),
        ends_at=at(w.t, 12),
    )
    TeamEventUser.objects.create(teamevent=item, user=jo, role="")
    TeamEventUser.objects.create(teamevent=item, user=al, role="")
    lines = move(host_client, w.run, w.f1, "11:15").json()["warnings"]
    assert any("Jo Judge is in the calendar item Briefing" in x for x in lines)
    assert any("Al Aide is in the calendar item Briefing" in x for x in lines)


def test_a_judge_invited_by_a_group_audience_warns(host_client, w, league):
    """An item for every soccer referee keeps a judge who referees soccer busy too, as it keeps
    them off matches (``staff_event_spans``), not only when they are named on it."""
    from core import audience as aud
    from soccer.tests.scheduling_helpers import eligible_referee

    judge = UserFactory(first_name="Jo", last_name="Judge")
    ref = eligible_referee(league)
    ref.person.user = judge
    ref.person.save()
    RunPerson.objects.create(run=w.run, user=judge, role="rescue.judge")
    TeamEvent.objects.create(
        tournament=w.t,
        name="Briefing",
        kind="briefing",
        starts_at=at(w.t, 11),
        ends_at=at(w.t, 12),
        audience={
            **aud.empty(),
            "sections": [{"kind": "referees", "discipline": "soccer", "all": True}],
        },
    )
    r = move(host_client, w.run, w.f1, "11:15")
    assert r.status_code == 409
    assert any("Jo Judge is in the calendar item Briefing" in x for x in r.json()["warnings"])


@pytest.mark.parametrize("scheduling", ["avoid", "try_to_avoid"])
def test_a_run_moved_into_an_avoid_period_of_its_league_warns(host_client, w, scheduling):
    """Avoid and Try to avoid periods ask before a run moves into them, as for a match."""
    import datetime

    from core.team_events.models import AVOID, TRY_TO_AVOID
    from core.tests.factories import make_event_block

    make_event_block(
        tournament=w.t,
        date=w.t.start_date,
        starts_at=datetime.time(11),
        ends_at=datetime.time(12),
        league=w.stage.league,
        name="Ceremony",
        scheduling={"avoid": AVOID, "try_to_avoid": TRY_TO_AVOID}[scheduling],
    )
    r = move(host_client, w.run, w.f1, "11:15")
    assert r.status_code == 409
    assert any("period Ceremony" in x for x in r.json()["warnings"])
    r = move(host_client, w.run, w.f1, "13:00")
    assert r.status_code == 200


def test_a_judge_who_referees_a_match_then_warns(host_client, w, league, stage):
    """The run side of the people clash: the judge's account referees an overlapping match."""
    from soccer.tests.factories import MatchRefereeFactory
    from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match

    judge = UserFactory(first_name="Jo", last_name="Judge")
    ref = eligible_referee(league)
    ref.person.user = judge
    ref.person.save()
    RunPerson.objects.create(run=w.run, user=judge, role="rescue.judge")
    match = scheduled_match(stage, start=at(w.t, 11), field=open_field(w.t))
    MatchRefereeFactory(match=match, referee=ref)

    r = move(host_client, w.run, w.f1, "11:05")
    assert r.status_code == 409
    assert any(f"Jo Judge referees {match.code} then" in x for x in r.json()["warnings"])


def test_a_run_moved_outside_its_fields_hours_asks_first(host_client, w):
    """The field's hours (here 09:00-12:00 on day one) apply to a run as to a match."""
    from soccer.tests.factories import FieldAvailabilityFactory

    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(9), ends_at=datetime.time(12))
    r = move(host_client, w.run, w.f1, "03:00")
    assert r.status_code == 409
    body = r.json()
    assert any("Line 1 is not open for" in x for x in body["warnings"])
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 9)
    r = move(host_client, w.run, w.f1, "03:00", confirm={"kinds": body["kinds"]})
    assert r.status_code == 200, r.content
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 3)
    assert move(host_client, w.run, w.f1, "11:00").status_code == 200


def test_a_run_moved_after_the_tournament_asks_first(host_client, w):
    later = (w.t.end_date + datetime.timedelta(days=40)).isoformat()
    payload = {
        "kind": "run",
        "id": w.run.pk,
        "version": w.run.version,
        "start": f"{later}T10:00",
        "table": w.f1.pk,
    }
    r = post(host_client, w.t, "calendar_move", payload)
    assert r.status_code == 409
    assert any("would not fit inside the tournament's dates" in x for x in r.json()["warnings"])
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 9)


def test_a_run_moved_onto_a_test_field_asks_first(host_client, w):
    w.f2.is_test = True
    w.f2.save()
    r = move(host_client, w.run, w.f2, "12:00")
    assert r.status_code == 409
    assert any("Line 2 is a test field" in x for x in r.json()["warnings"])
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_a_run_already_on_a_test_field_moves_along_it_without_asking(host_client, w):
    w.f1.is_test = True
    w.f1.save()
    r = move(host_client, w.run, w.f1, "12:00")
    assert r.status_code == 200, r.content


def test_the_played_warning_names_a_no_show():
    from rescue.calendar_moves import PLAYED_SENTENCE

    assert "no show" in PLAYED_SENTENCE
