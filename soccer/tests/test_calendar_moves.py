"""Drag and drop on the tournament calendar: the marks (amber, red, swap), the confirmations
and the writes (move, swap, event move), all through the schedule-change path."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer import warnings as registry
from soccer.models import Match
from soccer.schedule_changes import ScheduleChange, ScheduleChangeError, swap_match_slots
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25
from tests.calendar_tokens import with_tokens

pytestmark = pytest.mark.django_db

MIN25 = datetime.timedelta(minutes=25)


def api(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def minutes(h, m=0):
    return h * 60 + m


def play(stage, tournament, start, field, home, away, **kwargs):
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=at(tournament, *start),
        field=field,
        duration=MIN25,
        **kwargs,
    )


def _world(tournament, league, stage):
    slot_25(tournament)
    f1 = open_field(tournament, name="Table 1")
    f2 = open_field(tournament, name="Table 2")
    teams = {n: TeamFactory(league=league, name=n) for n in "ABCDEF"}
    w = type("W", (), {})()
    w.t, w.league, w.stage, w.f1, w.f2, w.teams = tournament, league, stage, f1, f2, teams
    # m (C-D) at 09:00 on Table 2; o (A-B) at 09:00 on Table 1: the swap target;
    # x (C-E) at 09:50 on Table 1: C is busy there, so Table 2 at 09:50 is red for m.
    w.m = play(stage, tournament, (9, 0), f2, teams["C"], teams["D"])
    w.o = play(stage, tournament, (9, 0), f1, teams["A"], teams["B"])
    w.x = play(stage, tournament, (9, 50), f1, teams["C"], teams["E"])
    return w


@pytest.fixture
def w(tournament, league, stage):
    return _world(tournament, league, stage)


def marks(host_client, w, match, **extra):
    day = w.t.start_date.isoformat()
    r = host_client.get(
        api("calendar_marks", w.t), {"kind": "match", "id": match.pk, "days": day, **extra}
    )
    assert r.status_code == 200, r.content
    data = r.json()
    return data, {(m["table"], m["start"]): m for m in data["marks"]}


def post(client, url, payload):
    return client.post(
        url, json.dumps(with_tokens(payload, client, url)), content_type="application/json"
    )


def move_payload(w, match, start, field, **extra):
    match.refresh_from_db()
    day = w.t.start_date.isoformat()
    return {
        "match": match.pk,
        "version": match.version,
        "start": f"{day}T{start}",
        "table": field.pk,
        **extra,
    }


# --- the marks ---------------------------------------------------------------------------------


def test_marks_follow_the_leagues_slot_grid_and_name_swap_amber_and_red(host_client, w):
    data, found = marks(host_client, w, w.m)
    assert data["step"] == 25 and data["duration"] == 25
    # Another match's slot is a swap (09:00 on Table 1), naming that match.
    swap = found[(w.f1.pk, minutes(9))]
    assert swap["level"] == "swap" and swap["swap"] == w.o.pk
    # The same team (C) is in x at 09:50 on Table 1, so Table 2 at 09:50 is red: two places at once.
    red = found[(w.f2.pk, minutes(9, 50))]
    assert red["level"] == "red" and "already plays" in " ".join(red["reasons"])
    # Grid points only: 09:25 is a grid point, 09:30 is not a mark key at all.
    assert (w.f2.pk, minutes(9, 30)) not in found


def test_an_event_for_a_team_of_the_match_marks_the_slot_amber(host_client, w, tournament):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 10, 15),
        ends_at=at(tournament, 10, 40),
    )
    event.teams.set([w.teams["D"]])
    _data, found = marks(host_client, w, w.m)
    amber = found[(w.f2.pk, minutes(10, 15))]
    assert amber["level"] == "amber" and "Interview" in " ".join(amber["reasons"])
    assert (w.f2.pk, minutes(11, 5)) not in found  # a clear slot has no mark


def test_dropping_on_a_lunch_band_warns_amber_and_never_blocks(host_client, w, tournament):
    TeamEvent.objects.create(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 40),
    )
    _data, found = marks(host_client, w, w.m)
    amber = found[(w.f2.pk, minutes(10, 15))]
    assert amber["level"] == "amber" and "Overlaps Lunch (10:00-10:40)" in amber["reasons"]
    url = api("calendar_move", tournament)
    payload = move_payload(w, w.m, "10:15", w.f2)
    asked = post(host_client, url, payload)
    assert asked.status_code == 409 and "team_event_overlap" in asked.json()["kinds"]
    payload["confirm"] = {"kinds": asked.json()["kinds"]}
    assert post(host_client, url, payload).status_code == 200  # confirmed, so it saves


def test_marks_need_edit_rights_in_the_league(client_for, w):
    other = LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")
    assert other.pk != w.league.pk
    assert client_for("rescue.committee").get(
        api("calendar_marks", w.t), {"kind": "match", "id": w.m.pk}
    ).status_code in (403, 404)


# --- moving a match ----------------------------------------------------------------------------


def test_a_clear_move_saves_and_is_audited(host_client, w):
    r = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code == 200 and r.json()["ok"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 11, 5) and w.m.version == 1
    entry = LogEntry.objects.filter(object_pk=str(w.m.pk), changes__has_key="scheduled_start")
    assert entry.exists()


def test_an_amber_slot_asks_then_saves_and_logs_the_confirmation(host_client, w, tournament):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 10, 15),
        ends_at=at(tournament, 10, 40),
    )
    event.teams.set([w.teams["D"]])
    url = api("calendar_move", tournament)
    payload = move_payload(w, w.m, "10:15", w.f2)
    r = post(host_client, url, payload)
    assert r.status_code == 409
    asked = r.json()
    assert asked["needs_confirm"] and not asked["strong"] and "team_event_overlap" in asked["kinds"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(tournament, 9)  # nothing written yet
    payload["confirm"] = {"kinds": asked["kinds"]}
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(tournament, 10, 15)
    assert LogEntry.objects.filter(
        object_pk=str(w.m.pk), changes__has_key="confirmed_team_event"
    ).exists()


def test_a_red_slot_needs_the_stronger_confirmation_and_is_never_refused(host_client, w):
    url = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "09:50", w.f2)
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["strong"]
    # An amber-only confirmation is not enough for a red slot.
    payload["confirm"] = {"kinds": r.json()["kinds"]}
    assert post(host_client, url, payload).status_code == 409
    payload["confirm"] = {"kinds": r.json()["kinds"], "accepted": r.json()["accepted"]}
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9, 50)
    log = LogEntry.objects.filter(object_pk=str(w.m.pk), changes__has_key="accepted_problems")
    assert log.exists()  # the accepted clash is on the audit trail


def test_v3_17_the_red_confirmation_covers_only_the_clashes_that_were_shown(host_client, w):
    url = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "09:50", w.f2)
    first = post(host_client, url, payload).json()
    assert first["strong"] and first["accepted"]
    # A bare "strong" flag no longer passes.
    payload["confirm"] = {"kinds": first["kinds"], "strong": True}
    assert post(host_client, url, payload).status_code == 409
    # Another red clash appears after the question: table 2 stops serving the league.
    w.f2.leagues.set([LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")])
    payload = move_payload(w, w.m, "09:50", w.f2)
    payload["confirm"] = {"kinds": first["kinds"], "accepted": first["accepted"]}
    again = post(host_client, url, payload)
    assert again.status_code == 409 and again.json()["strong"]
    assert set(again.json()["accepted"]) > set(first["accepted"])  # the new clash is named
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)
    payload["confirm"] = {"kinds": again.json()["kinds"], "accepted": again.json()["accepted"]}
    assert post(host_client, url, payload).status_code == 200


def test_a_faded_match_needs_its_own_confirmation(host_client, w):
    url = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", w.f2, faded=True)
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["faded"] and not r.json()["strong"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)
    payload["confirm"] = {"faded": True}
    assert post(host_client, url, payload).status_code == 200
    # A stage hint that is not the match's stage means the same (an embedded calendar).
    other_stage = StageFactory(league=w.league, name="Round 2", stage_type="round_robin")
    payload = move_payload(w, w.m, "11:30", w.f2, stage=other_stage.pk)
    assert post(host_client, url, payload).status_code == 409
    # The match's own stage never asks.
    payload = move_payload(w, w.m, "11:30", w.f2, stage=w.stage.pk)
    assert post(host_client, url, payload).status_code == 200


def test_q3_a_table_that_does_not_take_the_league_is_a_red_confirmation(host_client, w):
    other = LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")
    only_other = open_field(w.t, name="Table 9")
    only_other.leagues.set([other])
    url = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", only_other)
    r = post(host_client, url, payload)
    body = r.json()
    assert r.status_code == 409 and body["needs_confirm"] and body["strong"]
    assert any("Table 9 is not set up for" in line and "OTH" in line for line in body["warnings"])
    assert registry.WRONG_LEAGUE_TABLE in {k.split(":", 1)[1] for k in body["accepted"]}
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9) and w.m.field_id == w.f2.pk
    # An amber-only answer is not enough; the red one writes it and the audit names it.
    payload["confirm"] = {"kinds": body["kinds"]}
    assert post(host_client, url, payload).status_code == 409
    payload["confirm"] = {"kinds": body["kinds"], "accepted": body["accepted"]}
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.field_id == only_other.pk
    assert LogEntry.objects.filter(
        object_pk=str(w.m.pk), changes__has_key="accepted_problems"
    ).exists()


def test_q3_marks_show_a_table_of_another_league_red(host_client, w):
    other = LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")
    only_other = open_field(w.t, name="Table 9")
    only_other.leagues.set([other])
    _data, found = marks(host_client, w, w.m)
    red = found[(only_other.pk, minutes(11, 5))]
    assert red["level"] == "red" and "not set up for" in " ".join(red["reasons"])


def test_q3_a_time_outside_the_tournament_dates_is_a_red_confirmation(host_client, w):
    url = api("calendar_move", w.t)
    late = (w.t.end_date + datetime.timedelta(days=3)).isoformat()
    payload = move_payload(w, w.m, "11:05", w.f2)
    payload["start"] = f"{late}T11:05"
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["strong"]
    assert any("tournament dates" in line for line in r.json()["warnings"])
    payload["confirm"] = {"kinds": r.json()["kinds"], "accepted": r.json()["accepted"]}
    # (The table has no playing time that day either: both red clashes are accepted together.)
    assert post(host_client, url, payload).status_code == 200


def test_q3_two_matches_on_one_table_at_one_time_stay_refused_as_a_swap(host_client, w):
    # x sits on Table 1 at 09:50; dropping m there on Table 1 overlaps it: a swap, never red.
    url = api("calendar_move", w.t)
    r = post(host_client, url, move_payload(w, w.m, "09:50", w.f1))
    assert r.status_code == 400
    assert "swap" in r.json()["error"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9) and w.m.field_id == w.f2.pk


def test_a_stale_version_is_a_conflict(host_client, w):
    payload = move_payload(w, w.m, "11:05", w.f2)
    payload["version"] = payload["version"] - 1 if payload["version"] else 7
    r = post(host_client, api("calendar_move", w.t), payload)
    assert r.status_code == 409 and r.json()["stale"]


def test_an_unplaced_match_can_be_dropped_on_the_grid(host_client, w):
    m = MatchFactory(stage=w.stage, scheduled_start=None, field=None, duration=MIN25)
    r = post(host_client, api("calendar_move", w.t), move_payload(w, m, "11:05", w.f1))
    assert r.status_code == 200
    m.refresh_from_db()
    assert m.scheduled_start == at(w.t, 11, 5) and m.field_id == w.f1.pk


def test_moves_respect_the_league_and_the_archive_lock(client_for, host_client, w):
    committee = client_for("rescue.committee")
    r = post(committee, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code in (403, 404)
    w.t.is_archived = True
    w.t.save()
    r = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code == 423
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def test_a_bad_body_is_a_400(host_client, w):
    r = host_client.post(api("calendar_move", w.t), "not json", content_type="application/json")
    assert r.status_code == 400


# --- swapping ----------------------------------------------------------------------------------


def swap_payload(a, b, **extra):
    a.refresh_from_db()
    b.refresh_from_db()
    return {"a": a.pk, "b": b.pk, "versions": {"a": a.version, "b": b.version}, **extra}


def test_a_swap_always_asks_and_is_one_audited_operation(host_client, w):
    url = api("calendar_swap", w.t)
    first = (w.m.scheduled_start, w.m.field_id)
    second = (w.o.scheduled_start, w.o.field_id)
    payload = swap_payload(w.m, w.o)
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["swap"] and "swap slots" in r.json()["warnings"][0]
    w.m.refresh_from_db()
    assert (w.m.scheduled_start, w.m.field_id) == first  # nothing written without the answer
    payload["confirm"] = {
        "swap": True,
        "kinds": r.json()["kinds"],
        "accepted": r.json()["accepted"],
    }
    r = post(host_client, url, payload)
    assert r.status_code == 200, r.content
    w.m.refresh_from_db()
    w.o.refresh_from_db()
    assert (w.m.scheduled_start, w.m.field_id) == second
    assert (w.o.scheduled_start, w.o.field_id) == first
    assert w.m.version == 1 and w.o.version == 1
    for match in (w.m, w.o):
        assert LogEntry.objects.filter(
            object_pk=str(match.pk), changes__has_key="scheduled_start"
        ).exists()


def test_v3_18_a_faded_swap_explains_why_it_asks(host_client, w):
    url = api("calendar_swap", w.t)
    r = post(host_client, url, swap_payload(w.m, w.o, faded=True))
    body = r.json()
    assert r.status_code == 409 and body["swap"] and body["faded"]
    assert len(body["warnings"]) == 2 and "faded" in body["warnings"][1]
    plain = post(host_client, url, swap_payload(w.m, w.o)).json()
    assert len(plain["warnings"]) == 1 and not plain["faded"]


def test_a_swap_with_a_stale_version_changes_nothing(host_client, w):
    payload = swap_payload(w.m, w.o)
    Match.objects.filter(pk=w.o.pk).update(version=5)
    payload["confirm"] = {"swap": True}
    r = post(host_client, api("calendar_swap", w.t), payload)
    assert r.status_code == 409 and r.json()["stale"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9) and w.m.field_id == w.f2.pk


def test_v3_3_a_swap_without_both_versions_is_a_400_and_writes_nothing(host_client, w):
    url = api("calendar_swap", w.t)
    full = swap_payload(w.m, w.o, confirm={"swap": True})
    for versions in (None, {}, {"a": w.m.version}, {"a": "1", "b": 0}, [1, 2]):
        payload = {k: v for k, v in full.items() if k != "versions"}
        if versions is not None:
            payload["versions"] = versions
        r = post(host_client, url, payload)
        assert r.status_code == 400, (versions, r.content)
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9) and w.m.field_id == w.f2.pk


def test_swap_match_slots_service_swaps_and_refuses_unplaced(w):
    swap_match_slots(w.m, w.o, confirmed_kinds={"off_grid", "team_rest"})
    w.m.refresh_from_db()
    assert w.m.field_id == w.f1.pk
    unplaced = MatchFactory(stage=w.stage, scheduled_start=None, field=None, duration=MIN25)
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(w.m, unplaced)
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(w.m, w.m)


def test_v3_10_a_save_that_does_not_move_the_match_does_not_ask_about_its_event_again(
    w, tournament
):
    from soccer.schedule_changes import change_schedule

    TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 9, 5),
        ends_at=at(tournament, 9, 20),
        published_at=timezone.now(),
    ).teams.set([w.teams["D"]])
    soft = TeamEvent.objects.create(
        tournament=tournament,
        name="Soft",
        kind="soft",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 9, 25),
    )
    assert soft.pk
    w.m.refresh_from_db()
    stay = [ScheduleChange(w.m, w.m.version, w.m.scheduled_start, w.f2)]
    change_schedule(stay, persist=False)  # no ScheduleChangeError: it already sat on the event
    # Moving it (even within the event) or to another table asks.
    other_table = [
        ScheduleChange(
            w.m, w.m.version, w.m.scheduled_start, open_field(tournament, name="Table 3")
        )
    ]
    with pytest.raises(ScheduleChangeError) as asked:
        change_schedule(other_table, persist=False)
    assert asked.value.needs_confirm and "team_event_overlap" in asked.value.confirm_kinds
    later = [ScheduleChange(w.m, w.m.version, at(tournament, 9, 10), w.f2)]
    with pytest.raises(ScheduleChangeError) as asked:
        change_schedule(later, persist=False, check_grid=False)
    assert asked.value.needs_confirm


# --- events ------------------------------------------------------------------------------------


@pytest.fixture
def interview(w, tournament):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 14),
        ends_at=at(tournament, 14, 30),
        published_at=timezone.now(),
    )
    event.teams.set([w.teams["D"]])
    return event


def test_event_marks_show_where_it_would_overlap_a_teams_matches(host_client, w, interview):
    r = host_client.get(
        api("calendar_marks", w.t),
        {
            "kind": "event",
            "id": interview.pk,
            "days": w.t.start_date.isoformat(),
            "from": 480,
            "to": 1080,
        },
    )
    assert r.status_code == 200
    starts = {m["start"] for m in r.json()["marks"]}
    assert minutes(9) in starts and minutes(9, 10) in starts  # team D plays 09:00-09:25
    assert minutes(10) not in starts


def test_moving_an_event_keeps_its_length_and_asks_about_overlaps(host_client, w, interview):
    url = api("calendar_event_move", w.t)
    day = w.t.start_date.isoformat()
    r = post(host_client, url, {"event": interview.pk, "start": f"{day}T09:10"})
    assert r.status_code == 409 and r.json()["overlaps"]
    interview.refresh_from_db()
    assert interview.starts_at == at(w.t, 14)
    r = post(
        host_client,
        url,
        {"event": interview.pk, "start": f"{day}T09:10", "confirm": {"overlaps": True}},
    )
    assert r.status_code == 200
    interview.refresh_from_db()
    assert interview.starts_at == at(w.t, 9, 10) and interview.ends_at == at(w.t, 9, 40)
    r = post(host_client, url, {"event": interview.pk, "start": f"{day}T11:00"})
    assert r.status_code == 200


def test_v3_13_a_non_object_confirm_on_an_event_move_is_a_400(host_client, w, interview):
    url = api("calendar_event_move", w.t)
    day = w.t.start_date.isoformat()
    for bad in ("yes", 3, [1]):
        r = post(host_client, url, {"event": interview.pk, "start": f"{day}T11:00", "confirm": bad})
        assert r.status_code == 400, (bad, r.status_code)


def test_event_moves_follow_who_may_edit_the_event(client_for, host_client, w, tournament):
    everyone = TeamEvent.objects.create(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        starts_at=at(tournament, 12),
        ends_at=at(tournament, 13),
    )
    day = tournament.start_date.isoformat()
    body = {"event": everyone.pk, "start": f"{day}T12:30"}
    assert (
        post(client_for("soccer.committee"), api("calendar_event_move", w.t), body).status_code
        == 403
    )
    assert post(host_client, api("calendar_event_move", w.t), body).status_code == 200
    tournament.is_archived = True
    tournament.save()
    assert post(host_client, api("calendar_event_move", w.t), body).status_code == 423


# --- dropping a match back: unplace ------------------------------------------------------------


def unplace_payload(match, **extra):
    match.refresh_from_db()
    return {"match": match.pk, "version": match.version, **extra}


def test_a_match_dropped_back_is_unplaced_audited_and_loses_its_referees(host_client, w):
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    MatchRefereeFactory(match=w.m)
    before = w.m.version
    url = api("calendar_unplace", w.t)
    payload = unplace_payload(w.m, stage=w.stage.pk)
    # Q5: it asks first and says how many referee assignments go; nothing is written.
    asked = post(host_client, url, payload)
    assert asked.status_code == 409 and asked.json()["needs_confirm"]
    assert asked.json()["referees"] == 2
    (line,) = asked.json()["warnings"]
    # It names what goes: the time, the table and the referees, with their names.
    assert line.startswith(f"Unscheduling {w.m.code} removes its time (")
    assert "its field (" in line and "2 referee assignments (" in line
    w.m.refresh_from_db()
    assert w.m.scheduled_start is not None and MatchReferee.objects.filter(match=w.m).count() == 2
    # A confirmation for another number does not pass (one was added meanwhile).
    payload["confirm"] = {"referees": 1}
    assert post(host_client, url, payload).status_code == 409
    logs = LogEntry.objects.count()
    payload["confirm"] = {"referees": 2}
    r = post(host_client, url, payload)
    assert r.status_code == 200 and r.json()["ok"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start is None and w.m.field_id is None
    assert w.m.version == before + 1
    assert not MatchReferee.objects.filter(match=w.m).exists()
    entry = LogEntry.objects.order_by("-pk").first()
    assert LogEntry.objects.count() > logs
    assert entry.object_pk == str(w.m.pk) and "scheduled_start" in entry.changes
    assert entry.additional_data.get("unplaced") is True
    assert entry.additional_data.get("referees_removed") == 2


def test_q5_one_assignment_is_named_in_the_singular_and_none_asks_nothing(host_client, w):
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    asked = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert "1 referee assignment (" in asked.json()["warnings"][0]
    # w.o has no referees: no question.
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.o))
    assert r.status_code == 200


def test_q5_a_stale_count_under_the_lock_changes_nothing(w, host):
    from soccer.calendar_moves import unplace_match
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    with pytest.raises(ScheduleChangeError) as exc:
        unplace_match(w.m, w.m.version, actor=host)  # nobody was asked
    assert exc.value.stale
    w.m.refresh_from_db()
    assert w.m.scheduled_start is not None and MatchReferee.objects.filter(match=w.m).count() == 1


def test_unplacing_an_unplaced_match_changes_nothing(host_client, w):
    m = MatchFactory(stage=w.stage, scheduled_start=None, field=None, duration=MIN25)
    version = m.version
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(m))
    assert r.status_code == 200
    m.refresh_from_db()
    assert m.version == version


def test_unplace_with_a_stale_version_is_a_conflict(host_client, w):
    payload = unplace_payload(w.m)
    payload["version"] += 5
    r = post(host_client, api("calendar_unplace", w.t), payload)
    assert r.status_code == 409 and r.json()["stale"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def test_unplacing_a_faded_match_asks_first(host_client, w, league):
    # Always after ``w.stage``: the factory's order counts up over the whole test run, so a fixed
    # number can collide with it (unique per league) in a long-lived worker.
    other = StageFactory(league=league, name="Other", order=w.stage.order + 1)
    m = play(other, w.t, (10, 0), w.f1, w.teams["E"], w.teams["F"])
    asked = post(host_client, api("calendar_unplace", w.t), unplace_payload(m, stage=w.stage.pk))
    assert asked.status_code == 409 and asked.json()["needs_confirm"] and asked.json()["faded"]
    m.refresh_from_db()
    assert m.scheduled_start is not None
    ok = post(
        host_client,
        api("calendar_unplace", w.t),
        unplace_payload(m, stage=w.stage.pk, confirm={"faded": True}),
    )
    assert ok.status_code == 200
    m.refresh_from_db()
    assert m.scheduled_start is None


def test_unplace_respects_the_league_and_the_archive_lock(client_for, host_client, w):
    committee = client_for("rescue.committee")
    r = post(committee, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert r.status_code in (403, 404)
    w.t.is_archived = True
    w.t.save()
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert r.status_code == 423
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


# --- the publish split button (step 8) ---------------------------------------------------------


def _make_internal():
    for match in Match.objects.all():
        match.visibility, match.published_at, match.published_snapshot = "internal", None, None
        match.save()


def test_the_calendar_publishes_and_unpublishes_the_selection(host_client, w):
    _make_internal()
    url = api("calendar_publish", w.t)
    r = post(host_client, url, {"verb": "publish", "matches": [w.m.pk, w.o.pk]})
    assert r.status_code == 200 and "Published 2 match" in r.json()["message"]
    w.m.refresh_from_db()
    assert w.m.is_published
    data = host_client.get(api("calendar_data", w.t)).json()
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.m.pk] == "published"
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.x.pk] == "internal"
    r = post(host_client, url, {"verb": "unpublish", "matches": [w.m.pk]})
    assert r.status_code == 200
    w.m.refresh_from_db()
    assert not w.m.is_published


def test_the_calendar_publish_refuses_a_bad_verb_and_other_leagues(client_for, host_client, w):
    _make_internal()
    url = api("calendar_publish", w.t)
    assert post(host_client, url, {"verb": "nope", "matches": [w.m.pk]}).status_code == 400
    assert post(host_client, url, {"verb": "publish", "matches": []}).status_code == 400
    committee = client_for("rescue.committee")
    assert post(committee, url, {"verb": "publish", "matches": [w.m.pk]}).status_code in (
        400,
        403,
        404,
    )
    w.m.refresh_from_db()
    assert not w.m.is_published
    w.t.is_archived = True
    w.t.save()
    assert post(host_client, url, {"verb": "publish", "matches": [w.m.pk]}).status_code == 423


def test_v3_14_the_archive_lock_answers_423_with_a_reason_the_page_can_read(host_client, w):
    w.t.is_archived = True
    w.t.save()
    r = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code == 423
    assert r.json()["reason"] == "archived" and r.json()["ok"] is False


def test_v3_15_a_swap_target_that_is_gone_is_a_404_not_a_500(host_client, w):
    payload = swap_payload(w.m, w.o)
    payload["b"] = w.o.pk + 9999
    assert post(host_client, api("calendar_swap", w.t), payload).status_code == 404


# --- W-3: a played match can be dragged, shifted and swapped, with the red confirmation ---------

PLAYED_SENTENCE = (
    "This match has already been played. Its result stays; only the schedule record changes."
)


def _played(match):
    from tests.audit_guard import unlogged_writes

    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=3, away_goals=1, home_points=3, away_points=0
        )
    match.refresh_from_db()
    return match


def test_marks_are_offered_for_a_played_match(host_client, w):
    _played(w.m)
    _data, found = marks(host_client, w, w.m)
    assert found  # not a 403: a played match can be dragged


def test_dragging_a_played_match_asks_the_red_question_then_moves_it(host_client, w):
    _played(w.m)
    url = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", w.f2)
    r = post(host_client, url, payload)
    assert r.status_code == 409
    asked = r.json()
    assert asked["strong"] and asked["needs_confirm"]
    assert asked["warnings"] == [f"{w.m.code}: {PLAYED_SENTENCE}"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)  # nothing written by the question

    # The amber kinds alone do not cover it.
    payload["confirm"] = {"kinds": asked["kinds"]}
    assert post(host_client, url, payload).status_code == 409
    payload["confirm"] = {"kinds": asked["kinds"], "accepted": asked["accepted"]}
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 11, 5)
    assert (w.m.status, w.m.home_goals, w.m.away_goals) == (Match.Status.COMPLETED, 3, 1)
    assert LogEntry.objects.filter(
        object_pk=str(w.m.pk), changes__has_key="confirmed_played_match"
    ).exists()


def test_swapping_with_a_played_match_is_a_red_confirmation(host_client, w):
    _played(w.o)
    url = api("calendar_swap", w.t)
    payload = {
        "a": w.m.pk,
        "b": w.o.pk,
        "versions": {"a": w.m.version, "b": w.o.version},
        "confirm": {"swap": True},
    }
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["strong"]
    assert any(PLAYED_SENTENCE in line for line in r.json()["warnings"])
    payload["confirm"] = {
        "swap": True,
        "kinds": r.json()["kinds"],
        "accepted": r.json()["accepted"],
    }
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    w.o.refresh_from_db()
    assert w.m.field_id == w.f1.pk and w.o.field_id == w.f2.pk


def test_a_played_match_taken_off_the_calendar_is_a_red_confirmation(host_client, w):
    _played(w.m)
    url = api("calendar_unplace", w.t)
    payload = {"match": w.m.pk, "version": w.m.version}
    r = post(host_client, url, payload)
    assert r.status_code == 409 and r.json()["strong"]
    assert any(PLAYED_SENTENCE in line for line in r.json()["warnings"])
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)
    payload["confirm"] = {"kinds": r.json()["kinds"]}
    assert post(host_client, url, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start is None and w.m.is_played  # the result stays


def test_the_calendar_page_marks_a_played_match_as_editable(host_client, w):
    _played(w.m)
    data = host_client.get(api("calendar_data", w.t)).json()
    item = next(m for m in data["matches"] if m["id"] == w.m.pk)
    assert item["done"] and item["edit"]


# --- dragging a selection (P-C11) ---------------------------------------------------------------


def shift_body(w, matches, minutes, **extra):
    rows = []
    for m in matches:
        m.refresh_from_db()
        rows.append({"id": m.pk, "version": m.version})
    return {"matches": rows, "minutes": minutes, **extra}


def test_a_selection_drag_asks_with_the_head_line_then_moves_every_match(host_client, w):
    url = api("calendar_shift", w.t)
    body = shift_body(w, [w.o, w.x], 25)
    asked = post(host_client, url, body)
    assert asked.status_code == 409
    j = asked.json()
    assert j["needs_confirm"] and j["shift"] and j["head"].startswith("Move 2 matches: ")
    assert "→" in j["head"]
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9)  # nothing written yet
    # Published matches require acknowledgement along with the preview token.
    r = post(host_client, url, {**body, "confirm": {"shift": True, "token": j["token"]}})
    assert r.status_code == 409 and r.json()["published"] == 2
    r = post(
        host_client,
        url,
        {**body, "confirm": {"shift": True, "published": True, "token": r.json()["token"]}},
    )
    assert r.status_code == 200, r.content
    w.o.refresh_from_db()
    w.x.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9, 25) and w.x.scheduled_start == at(w.t, 10, 15)


def test_a_selection_drag_marks_each_match_before_the_drop(host_client, w):
    body = shift_body(w, [w.m], 50, preview=True)  # C plays x at 09:50
    levels = post(host_client, api("calendar_shift", w.t), body).json()["levels"]
    assert levels == {str(w.m.pk): "red"}
    clear = post(host_client, api("calendar_shift", w.t), shift_body(w, [w.o], 25, preview=True))
    assert clear.json()["levels"][str(w.o.pk)] in ("ok", "amber")


def test_a_selection_drag_with_a_stale_version_is_a_conflict_with_the_state(host_client, w):
    body = shift_body(w, [w.o], 25)
    body["matches"][0]["version"] -= 1
    r = post(host_client, api("calendar_shift", w.t), body)
    assert r.status_code == 409 and r.json()["stale"] and "state" in r.json()
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9)


def test_a_red_selection_drag_needs_the_stronger_confirmation(host_client, w):
    url = api("calendar_shift", w.t)
    body = shift_body(w, [w.m], 50)
    asked = post(host_client, url, {**body, "confirm": {"shift": True, "published": True}})
    assert asked.status_code == 409 and asked.json()["strong"]
    confirm = {"shift": True, "strong": True, "published": True, "token": asked.json()["token"]}
    ok = post(host_client, url, {**body, "confirm": confirm})
    assert ok.status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9, 50)


def test_a_selection_drag_is_for_one_stage_in_steps_of_five_and_needs_edit_rights(
    host_client, schedule_viewer_for, w
):
    url = api("calendar_shift", w.t)
    assert post(host_client, url, shift_body(w, [w.o], 7)).status_code == 400
    assert post(host_client, url, {"matches": [], "minutes": 5}).status_code == 400
    r = post(schedule_viewer_for(w.t), url, shift_body(w, [w.o], 25))
    assert r.status_code == 403


# --- INT-3 a: the "these are published" tick only confirms (P-P3) -------------------------------


def _publish(w, *matches):
    from soccer import publishing

    publishing.set_visibility(w.t, [m.pk for m in matches], publishing.PUBLISH)


def test_moving_published_matches_asks_for_the_tick_and_only_marks_them_changed(host_client, w):
    from core.models import OutboundEmail
    from soccer.published import CHANGED

    _publish(w, w.o, w.x)
    url = api("calendar_shift", w.t)
    body = shift_body(w, [w.o, w.x], 25)
    asked = post(host_client, url, {**body, "confirm": {"shift": True}})
    assert asked.status_code == 409 and asked.json()["published"] == 2
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9)  # nothing written without the tick
    r = post(
        host_client,
        url,
        {**body, "confirm": {"shift": True, "published": True, "token": asked.json()["token"]}},
    )
    assert r.status_code == 200, r.content
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9, 25) and w.o.publish_state == CHANGED
    assert not OutboundEmail.objects.exists()  # the teams are told at Publish, not by the move


def test_moving_unpublished_matches_needs_no_tick(host_client, w):
    for m in (w.o, w.x):
        m.visibility = "internal"
        m.save()
    url = api("calendar_shift", w.t)
    asked = post(host_client, url, {**shift_body(w, [w.o, w.x], 25), "confirm": {"shift": True}})
    assert asked.status_code == 409 and asked.json()["published"] == 0
    confirmed = post(
        host_client,
        url,
        {
            **shift_body(w, [w.o, w.x], 25),
            "confirm": {"shift": True, "token": asked.json()["token"]},
        },
    )
    assert confirmed.status_code == 200


# --- an old token is refused by every calendar command and nothing is written (RA-S4) -----------


def _stale_cases(w, interview):
    day = w.t.start_date.isoformat()
    return {
        "move": ("calendar_move", move_payload(w, w.m, "11:05", w.f2), w.m),
        "swap": ("calendar_swap", swap_payload(w.m, w.o), w.m),
        "unplace": ("calendar_unplace", unplace_payload(w.m), w.m),
        "shift": ("calendar_shift", shift_body(w, [w.o], 25), w.o),
        "publish": ("calendar_publish", {"verb": "publish", "matches": [w.m.pk]}, w.m),
        "event_move": (
            "calendar_event_move",
            {"event": interview.pk, "start": f"{day}T09:10"},
            interview,
        ),
        "move_column": (
            "calendar_move_column",
            {
                "source": w.f2.pk,
                "target": w.f1.pk,
                "since": f"{day}T08:00",
                "availability": "none",
            },
            w.m,
        ),
    }


@pytest.mark.parametrize(
    "command",
    ["move", "swap", "unplace", "shift", "publish", "event_move", "move_column"],
)
def test_an_old_token_is_refused_with_the_state_and_nothing_is_written(
    host_client, w, interview, command
):
    name, payload, row = _stale_cases(w, interview)[command]
    url = api(name, w.t)
    sent = with_tokens(payload, host_client, url)  # what the page held when it was loaded
    assert sent["tokens"], "the page holds tokens"
    if isinstance(row, Match):
        row.duration = row.duration + datetime.timedelta(minutes=1)
    else:
        row.name = "Changed by someone else"
    row.save()  # someone else's save: the version / updated_at moves on

    def world():
        return (
            sorted(
                Match.objects.values_list(
                    "pk", "version", "scheduled_start", "field_id", "visibility", "published_at"
                )
            ),
            sorted(TeamEvent.objects.values_list("pk", "updated_at", "starts_at", "published_at")),
            LogEntry.objects.count(),
        )

    before = world()
    response = host_client.post(url, json.dumps(sent), content_type="application/json")
    assert response.status_code == 409, response.content
    body = response.json()
    assert body["stale"] is True and "Nothing was saved" in body["message"]
    assert body["state"]["matches"] is not None  # the current calendar, so the page can catch up
    assert world() == before


def test_a_race_under_the_lock_answers_in_the_one_stale_shape_with_the_state(
    host_client, w, monkeypatch
):
    """RA-S1: the service's own stale refusal (a change between the check and the lock) used to
    answer {error, errors, stale} without ``state``; it must be the same answer as check_token's."""
    from soccer import calendar_moves

    def raced(*args, **kwargs):
        raise ScheduleChangeError(
            ["A match changed since you loaded the page. Reload."], stale=True
        )

    monkeypatch.setattr(calendar_moves, "commit", raced)
    r = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code == 409
    body = r.json()
    assert body["stale"] is True and "changed since you loaded the page" in body["message"]
    assert body["state"]["matches"] is not None


def test_the_shift_preview_offers_the_colliding_matches_and_pulls_them_in(host_client, w):
    """The calendar's Shift preview: m shifted 50 minutes meets x (team C); the preview names x as
    one to pull along, and ``expand`` adds it until nothing new collides. Nothing is written."""
    url = api("calendar_shift", w.t)
    first = post(host_client, url, shift_body(w, [w.m], 50, preview=True))
    assert first.status_code == 200, first.content
    j = first.json()
    assert w.x.pk in j["pullable"] and [r["id"] for r in j["matches"]] == [w.m.pk]
    assert j["warnings"] and j["levels"][str(w.m.pk)] == "red"
    pulled = post(host_client, url, shift_body(w, [w.m], 50, preview=True, expand=True)).json()
    assert {r["id"] for r in pulled["matches"]} >= {w.m.pk, w.x.pk}
    assert not set(pulled["pullable"]) & {r["id"] for r in pulled["matches"]}
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def test_the_shift_preview_never_pulls_a_match_of_another_stage(host_client, w):
    """y (D-F, another stage of the league) collides with m shifted to 09:50 (team D): it is
    reported, but never offered nor pulled in; the shift stays within m's stage."""
    other = StageFactory(league=w.league, name="Round 2", stage_type="round_robin")
    y = play(other, w.t, (9, 50), open_field(w.t), w.teams["D"], w.teams["F"])
    url = api("calendar_shift", w.t)
    for extra in ({}, {"expand": True}):
        j = post(host_client, url, shift_body(w, [w.m], 50, preview=True, **extra)).json()
        assert y.pk not in j["pullable"]
        assert y.pk not in {r["id"] for r in j["matches"]}
        assert any(w.m.code in line for line in j["warnings"])
    y.refresh_from_db()
    assert y.scheduled_start == at(w.t, 9, 50)


@pytest.mark.parametrize("minutes", [10**15, -(10**15), 14 * 1440 + 5])
def test_a_shift_beyond_two_weeks_is_refused_and_nothing_moves(host_client, w, minutes):
    before = w.m.scheduled_start
    r = post(host_client, api("calendar_shift", w.t), shift_body(w, [w.m], minutes))
    assert r.status_code == 400
    assert "14 days" in r.content.decode()
    w.m.refresh_from_db()
    assert w.m.scheduled_start == before
