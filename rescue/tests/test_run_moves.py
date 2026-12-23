"""Runs are movable on the calendar (#553, replacing D-RES-03-1): the move, unplace and shift
endpoints with ``kind: "run"``, the page data that shows the result, and the audit log."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from django.urls import reverse

from core import audience as aud
from core.calendar.page import build_calendar_data
from core.mixins import staff_snapshot
from core.models import TeamEvent
from core.team_events.models import AVOID, TRY_TO_AVOID, TeamEventUser
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_event_block,
)
from core.tests.item_people_helpers import _add, _volunteer
from rescue.calendar_moves import PLAYED_SENTENCE
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league, _run_stage
from soccer.tests.factories import FieldAvailabilityFactory, MatchRefereeFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match
from tests.calendar_tokens import with_tokens
from tests.helpers import make_caller
from tests.world import module_world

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
    """Move ``run`` (at the version the database holds unless ``version`` is given)."""
    day = run.stage.league.tournament.start_date.isoformat()
    payload = {
        "kind": "run",
        "id": run.pk,
        "version": RescueRun.objects.values_list("version", flat=True).get(pk=run.pk),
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


class World:
    pass


def build_world():
    """A Rescue Line stage with two fields and two runs (Ann on Line 1 at 9:00, Bob on Line 2 at
    10:00), a host, and a soccer league and stage for the tests that bring in referees."""
    t = TournamentFactory(is_public=False)
    stage = _run_stage(t)
    w = World()
    w.t, w.stage = t, stage
    w.f1 = RescueFieldFactory(tournament=t, name="Line 1")
    w.f2 = RescueFieldFactory(tournament=t, name="Line 2")
    w.ann, w.bob = (TeamFactory(league=stage.league, name=n) for n in ("Ann", "Bob"))
    w.run = RescueRunFactory(stage=stage, team=w.ann, field=w.f1, start_time=at(t, 9))
    w.other = RescueRunFactory(stage=stage, team=w.bob, field=w.f2, start_time=at(t, 10))
    w.host = make_caller("host", t)
    w.soccer_league = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    w.soccer_stage = StageFactory(league=w.soccer_league, name="Round 1", stage_type="round_robin")
    return w


w = module_world(build_world)


@pytest.fixture
def host_client(client, w):
    client.force_login(w.host)
    return client


def _judge(first, last, run):
    judge = UserFactory(first_name=first, last_name=last)
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")
    return judge


def _item(w, name, start, end, **extra):
    return TeamEvent.objects.create(
        tournament=w.t, name=name, kind=name.lower(), starts_at=start, ends_at=end, **extra
    )


def _warnings(response, status=409):
    assert response.status_code == status, response.content
    return response.json()["warnings"]


@pytest.mark.sweep
def test_a_run_moves_to_a_free_slot_with_its_audit_entry_and_is_refused_where_its_league_may_not_play(
    host_client, w
):
    assert shown(w.host, w.t, w.run)["edit"] is True
    r = move(host_client, w.run, w.f2, "11:00")
    assert r.status_code == 200, r.content
    assert r.json()["ok"] is True
    item = shown(w.host, w.t, w.run)
    assert (item["start"], item["table"]) == (11 * 60, w.f2.pk)
    assert item["token"] == item["version"] == w.run.version + 1
    entry = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(RescueRun), object_pk=str(w.run.pk)
    ).latest("timestamp")
    assert entry.actor == w.host
    assert {"start_time", "field"} <= set(entry.changes_dict)
    assert "version" not in entry.changes_dict

    maze = _rescue_league(w.t, abbrev="RM", name="Rescue Maze")
    elsewhere = RescueFieldFactory(tournament=w.t, name="Maze 1")
    elsewhere.leagues.add(maze)
    targets = (
        open_field(w.t, name="Table 1"),  # a soccer table
        FieldFactory(tournament=w.t, group="room", name="Room 1", short_name="Room 1"),
        elsewhere,  # another league's rescue field
    )
    for target in targets:
        r = move(host_client, w.run, target, "12:00")
        assert r.status_code == 400, target
        assert "not a rescue field" in r.json()["error"]
        w.run.refresh_from_db()
        assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 11))


def test_a_move_that_clashes_warns_and_leaves_the_run_where_it_is(host_client, w):
    """Every warning of the move check, one after the other: nothing is saved without a confirm."""
    jo = _judge("Jo", "Judge", w.run)
    RunPerson.objects.create(run=w.other, user=jo, role="rescue.judge")
    # Line 1 at 10:00 is free, but Jo judges the other run on Line 2 then.
    lines = _warnings(move(host_client, w.run, w.f1, "10:00"))
    assert lines == [
        f"Run {w.run.reference}: Jo Judge is already on run {w.other.reference} (Bob) then."
    ]

    body = move(host_client, w.run, w.f2, "10:05").json()  # the field is busy with another run
    assert body["needs_confirm"] is True and body["strong"] is False
    assert any("Line 2 already has run" in line for line in body["warnings"])

    second = RescueRunFactory(stage=w.stage, team=w.ann, field=w.f2, start_time=at(w.t, 11))
    expected = f"Ann already has run {second.reference} on Line 2."
    assert any(x.endswith(expected) for x in _warnings(move(host_client, w.run, w.f1, "11:05")))

    interview = _item(w, "Interview", at(w.t, 11), at(w.t, 11, 30))
    interview.teams.add(w.ann)
    lines = _warnings(move(host_client, w.run, w.f1, "11:10"))
    assert any("Ann is in the calendar item Interview" in x for x in lines)

    al = _judge("Al", "Aide", w.run)  # two judges on one calendar item are both named
    briefing = _item(w, "Briefing", at(w.t, 11, 40), at(w.t, 12, 40))
    TeamEventUser.objects.create(teamevent=briefing, user=jo, role="")
    TeamEventUser.objects.create(teamevent=briefing, user=al, role="")
    lines = _warnings(move(host_client, w.run, w.f1, "11:45"))
    assert any("Jo Judge is in the calendar item Briefing" in x for x in lines)
    assert any("Al Aide is in the calendar item Briefing" in x for x in lines)

    # an item for every soccer referee keeps a judge who referees soccer busy too, and so does
    # a match they referee
    kim = _judge("Kim", "Ref", w.run)
    ref = eligible_referee(w.soccer_league)
    ref.person.user = kim
    ref.person.save()
    _item(
        w,
        "Roundup",
        at(w.t, 13),
        at(w.t, 14),
        audience={
            **aud.empty(),
            "sections": [{"kind": "referees", "discipline": "soccer", "all": True}],
        },
    )
    lines = _warnings(move(host_client, w.run, w.f1, "13:15"))
    assert any("Kim Ref is in the calendar item Roundup" in x for x in lines)
    match = scheduled_match(w.soccer_stage, start=at(w.t, 15), field=open_field(w.t))
    MatchRefereeFactory(match=match, referee=ref)
    lines = _warnings(move(host_client, w.run, w.f1, "15:05"))
    assert any(f"Kim Ref referees {match.code} then" in x for x in lines)

    # outside the field's hours, after the tournament, onto a test field
    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(9), ends_at=datetime.time(12))
    lines = _warnings(move(host_client, w.run, w.f1, "03:00"))
    assert any("Line 1 is not open for" in x for x in lines)
    later = (w.t.end_date + datetime.timedelta(days=40)).isoformat()
    payload = {
        "kind": "run",
        "id": w.run.pk,
        "version": w.run.version,
        "start": f"{later}T10:00",
        "table": w.f1.pk,
    }
    lines = _warnings(post(host_client, w.t, "calendar_move", payload))
    assert any("would not fit inside the tournament's dates" in x for x in lines)
    w.f2.is_test = True
    w.f2.save()
    lines = _warnings(move(host_client, w.run, w.f2, "12:00"))
    assert any("Line 2 is a test field" in x for x in lines)

    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f1, at(w.t, 9))


@pytest.mark.sweep
def test_a_move_that_needs_confirming_saves_when_it_is_confirmed(host_client, w):
    r = move(host_client, w.run, w.f2, "10:05")
    assert r.status_code == 409
    kinds = r.json()["kinds"]
    r = move(host_client, w.run, w.f2, "10:05", confirm={"kinds": kinds})
    assert r.status_code == 200, r.content
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 10, 5))

    # a played run needs the red confirmation
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    r = move(host_client, w.run, w.f1, "11:00")
    assert r.status_code == 409
    assert r.json()["strong"] is True
    r = move(host_client, w.run, w.f1, "11:00", confirm={"kinds": r.json()["kinds"]})
    assert r.status_code == 200
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 11)
    assert "no show" in PLAYED_SENTENCE
    w.run.refresh_from_db()
    w.run.status = RescueRun.Status.PENDING
    w.run.save()

    # outside the field's hours (here 09:00-12:00 on day one): ask first, then it goes
    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(9), ends_at=datetime.time(12))
    r = move(host_client, w.run, w.f1, "03:00")
    assert r.status_code == 409
    r = move(host_client, w.run, w.f1, "03:00", confirm={"kinds": r.json()["kinds"]})
    assert r.status_code == 200, r.content
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 3)
    assert move(host_client, w.run, w.f1, "11:00").status_code == 200

    # Avoid and Try to avoid periods ask before a run moves into them, as for a match
    for hour, scheduling, name in ((13, AVOID, "Ceremony"), (15, TRY_TO_AVOID, "Cake")):
        make_event_block(
            tournament=w.t,
            date=w.t.start_date,
            starts_at=datetime.time(hour),
            ends_at=datetime.time(hour + 1),
            league=w.stage.league,
            name=name,
            scheduling=scheduling,
        )
        lines = _warnings(move(host_client, w.run, w.f1, f"{hour}:15"))
        assert any(f"period {name}" in x for x in lines)
    assert move(host_client, w.run, w.f1, "10:00").status_code == 200

    # a run already on a test field moves along it without asking
    w.f1.is_test = True
    w.f1.save()
    assert move(host_client, w.run, w.f1, "10:30").status_code == 200


@pytest.mark.sweep
def test_a_stale_run_is_a_409_with_the_fresh_state_and_only_schedule_editors_in_its_league_move_it(
    host_client, client_for, w
):
    run = w.run
    stale = run.version
    run.comment = "changed elsewhere"
    run.save()
    r = move(host_client, run, w.f2, "11:00", version=stale)
    assert r.status_code == 409
    assert r.json()["stale"] is True
    assert any(m["id"] == run.pk for m in r.json()["state"]["matches"] if m["kind"] == "run")
    for name, body in (
        ("calendar_unplace", {"kind": "run", "id": run.pk, "version": stale}),
        (
            "calendar_shift",
            {"kind": "run", "runs": [{"id": run.pk, "version": stale}], "minutes": 30},
        ),
    ):
        r = post(host_client, w.t, name, body)
        assert r.status_code == 409 and r.json()["stale"] and "state" in r.json(), name
    run.refresh_from_db()
    assert (run.field, run.start_time) == (w.f1, at(w.t, 9))

    outsider = Client()
    outsider.force_login(make_caller("soccer.committee", w.t))
    assert move(outsider, run, w.f2, "11:00").status_code == 403
    run.refresh_from_db()
    assert run.field == w.f1
    w.t.is_archived = True
    w.t.save()
    assert move(host_client, run, w.f2, "11:00").status_code == 423
    run.refresh_from_db()
    assert run.field == w.f1


def test_unplace_and_shift_move_runs_the_way_the_calendar_shows_them(host_client, w):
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

    for minutes in (10**15, 14 * 1440 + 5):  # beyond two weeks, either way: nothing moves
        for sign in (1, -1):
            rows = [{"id": w.run.pk, "version": RescueRun.objects.get(pk=w.run.pk).version}]
            body = {"kind": "run", "runs": rows, "minutes": sign * minutes}
            r = post(host_client, w.t, "calendar_shift", body)
            assert r.status_code == 400 and "14 days" in r.content.decode(), (minutes, sign)
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 9, 30)

    r = post(
        host_client,
        w.t,
        "calendar_unplace",
        {"kind": "run", "id": w.run.pk, "version": w.run.version},
    )
    assert r.status_code == 200, r.content
    item = shown(w.host, w.t, w.run)
    assert (item["day"], item["table"]) == (None, None)
    w.run.refresh_from_db()
    assert (w.run.start_time, w.run.field) == (None, w.f1)


def test_a_runs_length_is_its_rounds_slot_or_the_rules_time_limit_for_the_calendar_checks(
    host_client, w
):
    """One run length everywhere (``RescueRun.length``): the round's slot, or with no round the
    rule set's time limit; either way 15 minutes here, so an interview at 10:12 clashes."""
    w.run.round = RescueRoundFactory(stage=w.run.stage, slot_minutes=20)
    w.run.save()
    assert shown(w.host, w.t, w.run)["dur"] == 20  # the card is as long as the round slot
    # (the round slot's own length is test_run_length's; here only the rules time limit is walked
    # through the move check, which reads ``RescueRun.length`` either way)
    for length_from in ("rules time limit, no round",):
        if length_from == "round slot":
            w.run.round.slot_minutes = 15
            w.run.round.save()
        else:
            w.run.round = None
            set_time_limit(w.run.stage, 15 * 60)
        w.run.save()
        w.run.refresh_from_db()
        w.run.refresh_from_db()
        w.run.start_time, w.run.field = at(w.t, 9), w.f1
        w.run.save()
        interview = _item(w, "Interview", at(w.t, 10, 12), at(w.t, 10, 30))
        interview.teams.add(w.ann)
        # Moving the run to 10:00 on its field: Ann is still running at 10:12.
        r = move(host_client, w.run, w.f1, "10:00")
        assert r.status_code == 409, length_from
        assert any("Ann is in the calendar item Interview" in x for x in r.json()["warnings"])
        r = move(host_client, w.run, w.f1, "10:00", confirm={"kinds": r.json()["kinds"]})
        assert r.status_code == 200
        # Editing the interview: moving it away and back to 10:12 warns about the run too.
        url = api("calendar_event_move", w.t)
        day = w.t.start_date.isoformat()
        for start, status in (("13:00", 200), ("10:12", 409)):
            moved = with_tokens(
                {"event": interview.pk, "start": f"{day}T{start}"}, host_client, url
            )
            r = host_client.post(url, json.dumps(moved), content_type="application/json")
            assert r.status_code == status, (length_from, r.content)
        assert r.json()["overlaps"]
        interview.delete()


@pytest.mark.sweep
def test_saving_an_item_warns_for_a_run_on_its_location_or_with_its_people(host_client, w):
    """The other direction of the run move's check: an item at 10:00-10:30 on Line 2 (where
    Bob's run is at 10:00) or seating Bob's run's judge warns before it saves; on a free room
    with nobody seated only Bob's own run is in the way (the item is for the league's teams)."""
    jo = _volunteer(w.t, "", "", "Interviewer")
    jo.user.email = "jo@example.test"
    jo.user.save()
    RunPerson.objects.create(run=w.other, user=jo.user)
    room = FieldFactory(tournament=w.t, group="room", name="Room 1", short_name="Room 1")
    teams = [f"l:teams:{w.stage.league_id}"]
    cases = (
        (False, w.f2, "Line 2 is used by run {run} (Bob)", "is on run"),
        (True, room, "jo@example.test is on run {run} (Bob)", "is used by run"),
        (False, room, None, "run {run} (Bob)"),
    )
    for seat, location, warned, not_warned in cases:
        # For the league's teams only: someone in the audience would count as busy too.
        people = [("interviewer", f"user:{jo.user_id}")] if seat else []
        key = "interview" if seat else "presentation"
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
        TeamEvent.objects.all().delete()
