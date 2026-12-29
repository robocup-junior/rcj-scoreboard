"""Calendar drag and drop: played matches, selection drags and stale-token refusals."""

import pytest

from core.tests.factories import StageFactory
from soccer.models import Match
from soccer.tests.calendar_moves_helpers import (
    api,
    play,
    post,
    run_variants,
    shift_body,
)
from soccer.tests.calendar_moves_helpers import interview as interview
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = pytest.mark.django_db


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


def _swapping_with_a_played_match_is_a_red_confirmation(host_client, w):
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


def _a_played_match_taken_off_the_calendar_is_a_red_confirmation(host_client, w):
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


# --- dragging a selection (P-C11) ---------------------------------------------------------------


def _a_selection_drag_asks_with_the_head_line_then_moves_every_match(host_client, w):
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


def _a_selection_drag_is_for_one_stage_in_steps_of_five_and_needs_edit_rights(
    host_client, schedule_viewer_for, w
):
    url = api("calendar_shift", w.t)
    assert post(host_client, url, shift_body(w, [w.o], 7)).status_code == 400
    assert post(host_client, url, {"matches": [], "minutes": 5}).status_code == 400
    r = post(schedule_viewer_for(w.t), url, shift_body(w, [w.o], 25))
    assert r.status_code == 403


# --- INT-3 a: the "these are published" tick only confirms (P-P3) -------------------------------


def _moving_unpublished_matches_needs_no_tick(host_client, w):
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


OLD_TOKEN_COMMANDS = ["move", "swap", "unplace", "shift", "publish", "event_move", "move_column"]


def _the_shift_preview_never_pulls_a_match_of_another_stage(host_client, w):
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


def _a_shift_beyond_two_weeks_is_refused_and_nothing_moves(host_client, w):
    before = w.m.scheduled_start
    for minutes in (10**15, -(10**15), 14 * 1440 + 5):
        r = post(host_client, api("calendar_shift", w.t), shift_body(w, [w.m], minutes))
        assert r.status_code == 400, minutes
        assert "14 days" in r.content.decode()
        w.m.refresh_from_db()
        assert w.m.scheduled_start == before


def test_calendar_moves_shift_part_2(host_client, w, schedule_viewer_for, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 2 of 2.)"""
    run_variants(
        [
            _swapping_with_a_played_match_is_a_red_confirmation,
            _a_played_match_taken_off_the_calendar_is_a_red_confirmation,
            _a_selection_drag_asks_with_the_head_line_then_moves_every_match,
            _a_selection_drag_is_for_one_stage_in_steps_of_five_and_needs_edit_rights,
            _moving_unpublished_matches_needs_no_tick,
            _the_shift_preview_never_pulls_a_match_of_another_stage,
            _a_shift_beyond_two_weeks_is_refused_and_nothing_moves,
        ],
        host_client=host_client,
        host=host,
        w=w,
        schedule_viewer_for=schedule_viewer_for,
        monkeypatch=monkeypatch,
    )
