"""A match's own length on the calendar (SSC-006): the match panel's Length box writes the usual
move with ``length``, asks about the same clashes, and ``"league"`` (an empty box) clears it."""

import datetime

import pytest

from soccer.models import LeagueScheduleOverrides, Match
from soccer.schedule.timing import effective_match_duration
from soccer.tests.audit_helpers import log_entries
from soccer.tests.calendar_moves_helpers import move_payload
from soccer.tests.calendar_moves_helpers import w as w
from tests.facets import scenario
from tests.helpers import change, post_json, url

pytestmark = pytest.mark.django_db


def _resize(w, match, field, start, length, **extra):
    return move_payload(w, match, start, field, length=length, **extra)


def facet_a_longer_match_saves_its_own_length_and_is_audited(host_client, w):
    # o (A-B) on Table 1 at 09:00 until 09:40; the next match there starts at 09:50.
    r = post_json(
        host_client, url("calendar_move", w.t), _resize(w, w.o, w.f1, "09:00", 40), tokens=True
    )
    assert r.status_code == 200, r.content
    assert r.json()["message"] == f"{w.o.code} takes 40 min."
    w.o.refresh_from_db()
    assert w.o.duration == datetime.timedelta(minutes=40)
    assert log_entries(w.o, changes__has_key="duration").exists()


def facet_a_length_into_a_clash_asks_with_the_usual_warning_first(host_client, w):
    # m (C-D) on Table 2 at 09:00; C plays x on Table 1 at 09:50, so 55 minutes puts C in two places.
    address = url("calendar_move", w.t)
    payload = _resize(w, w.m, w.f2, "09:00", 55)
    asked = post_json(host_client, address, payload, tokens=True)
    assert asked.status_code == 409
    body = asked.json()
    assert body["needs_confirm"] and body["strong"]
    assert "already plays" in " ".join(body["warnings"])
    w.m.refresh_from_db()
    assert w.m.duration == datetime.timedelta(minutes=25)  # nothing written yet
    payload["confirm"] = {"kinds": body["kinds"], "accepted": body["accepted"]}
    assert post_json(host_client, address, payload, tokens=True).status_code == 200
    w.m.refresh_from_db()
    assert w.m.duration == datetime.timedelta(minutes=55)


def facet_a_length_into_the_next_match_on_the_table_is_refused_without_the_swap_hint(
    host_client, w
):
    # o on Table 1 at 09:00, x on Table 1 at 09:50: 55 minutes would put both on the table at once.
    r = post_json(
        host_client, url("calendar_move", w.t), _resize(w, w.o, w.f1, "09:00", 55), tokens=True
    )
    assert r.status_code == 400
    text = " ".join(r.json()["errors"])
    assert w.o.code in text and "already used by another match" in text and "swap" not in text
    w.o.refresh_from_db()
    assert w.o.duration == datetime.timedelta(minutes=25)


def facet_use_the_league_slot_length_clears_the_matchs_own_length(host_client, w):
    change(w.o, duration=datetime.timedelta(minutes=45))
    r = post_json(
        host_client,
        url("calendar_move", w.t),
        _resize(w, w.o, w.f1, "09:00", "league"),
        tokens=True,
    )
    assert r.status_code == 200, r.content
    assert r.json()["message"] == f"{w.o.code} uses the league slot length (25 min)."
    w.o.refresh_from_db()
    assert w.o.duration is None


def facet_a_length_off_the_5_minute_steps_is_a_bad_request(host_client, w):
    for length in (33, 0, None):
        r = post_json(
            host_client,
            url("calendar_move", w.t),
            _resize(w, w.m, w.f2, "09:00", length),
            tokens=True,
        )
        assert r.status_code == 400, length
        w.m.refresh_from_db()
        assert w.m.duration == datetime.timedelta(minutes=25)


def facet_the_feed_marks_every_stored_length_even_the_leagues_own(host_client, w):
    change(w.m, duration=None)
    change(w.o, duration=datetime.timedelta(minutes=40))
    r = host_client.get(url("calendar_data", w.t), {"day": w.t.start_date.isoformat()})
    assert r.status_code == 200, r.content
    own = {m["id"]: m["ownLength"] for m in r.json()["matches"] if m["kind"] == "match"}
    # m follows the league; x stores the league's 25 minutes (decision P-2), which a later change
    # of the league's slot does not move, so the box shows it and can clear it; o takes 40.
    assert own == {w.m.pk: False, w.x.pk: True, w.o.pk: True}


def facet_a_match_on_the_league_slot_length_follows_a_later_league_change(host_client, w):
    # "Use the league slot length" stores no copy: the match keeps duration=None and resolves
    # the league's length at read time, so a later change of the league's slot length shows up.
    # Its stored length was the league's own 25 minutes, which did not follow (decision P-2).
    change(w.o, duration=datetime.timedelta(minutes=25))
    r = post_json(
        host_client,
        url("calendar_move", w.t),
        _resize(w, w.o, w.f1, "09:00", "league"),
        tokens=True,
    )
    assert r.status_code == 200, r.content
    # Change the league's slot length after the match chose to follow it.
    LeagueScheduleOverrides.objects.update_or_create(
        league=w.o.stage.league, defaults={"match_duration": datetime.timedelta(minutes=30)}
    )
    # Reload from the DB so the match sees the new league override, not a cached one.
    match = Match.objects.get(pk=w.o.pk)
    assert match.duration is None
    assert effective_match_duration(match) == datetime.timedelta(minutes=30)
    # The calendar feed agrees: the entry carries the league's new length, not a stored copy.
    r = host_client.get(url("calendar_data", w.t), {"day": w.t.start_date.isoformat()})
    assert r.status_code == 200, r.content
    entry = {m["id"]: m for m in r.json()["matches"] if m["kind"] == "match"}[w.o.pk]
    assert entry["dur"] == 30
    assert entry["ownLength"] is False


test_calendar_match_length = scenario("host_client", "w")
