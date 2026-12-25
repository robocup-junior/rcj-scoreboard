"""Calendar drag and drop: played matches, selection drags and stale-token refusals."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.models import TeamEvent
from core.tests.factories import StageFactory
from soccer.models import Match
from soccer.schedule.changes import ScheduleChangeError
from soccer.tests.audit_helpers import log_entries
from soccer.tests.calendar_moves_helpers import interview as interview
from soccer.tests.calendar_moves_helpers import (
    move_payload,
    play,
    shift_body,
    swap_payload,
    unplace_payload,
)
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.scheduling_helpers import at, open_field
from tests.calendar_tokens import with_tokens
from tests.facets import scenario
from tests.helpers import change, post_json, url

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


def facet_dragging_a_played_match_asks_the_red_question_then_moves_it(host_client, w):
    _played(w.m)
    address = url("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", w.f2)
    r = post_json(host_client, address, payload, tokens=True)
    assert r.status_code == 409
    asked = r.json()
    assert asked["strong"] and asked["needs_confirm"]
    assert asked["warnings"] == [f"{w.m.code}: {PLAYED_SENTENCE}"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)  # nothing written by the question

    # The amber kinds alone do not cover it.
    payload["confirm"] = {"kinds": asked["kinds"]}
    assert post_json(host_client, address, payload, tokens=True).status_code == 409
    payload["confirm"] = {"kinds": asked["kinds"], "accepted": asked["accepted"]}
    assert post_json(host_client, address, payload, tokens=True).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 11, 5)
    assert (w.m.status, w.m.home_goals, w.m.away_goals) == (Match.Status.COMPLETED, 3, 1)
    assert log_entries(w.m, changes__has_key="confirmed_played_match").exists()


def facet_swapping_with_a_played_match_is_a_red_confirmation(host_client, w):
    _played(w.o)
    address = url("calendar_swap", w.t)
    payload = {
        "a": w.m.pk,
        "b": w.o.pk,
        "versions": {"a": w.m.version, "b": w.o.version},
        "confirm": {"swap": True},
    }
    r = post_json(host_client, address, payload, tokens=True)
    assert r.status_code == 409 and r.json()["strong"]
    assert any(PLAYED_SENTENCE in line for line in r.json()["warnings"])
    payload["confirm"] = {
        "swap": True,
        "kinds": r.json()["kinds"],
        "accepted": r.json()["accepted"],
    }
    assert post_json(host_client, address, payload, tokens=True).status_code == 200
    w.m.refresh_from_db()
    w.o.refresh_from_db()
    assert w.m.field_id == w.f1.pk and w.o.field_id == w.f2.pk


def facet_a_played_match_taken_off_the_calendar_is_a_red_confirmation(host_client, w):
    _played(w.m)
    address = url("calendar_unplace", w.t)
    payload = {"match": w.m.pk, "version": w.m.version}
    r = post_json(host_client, address, payload, tokens=True)
    assert r.status_code == 409 and r.json()["strong"]
    assert any(PLAYED_SENTENCE in line for line in r.json()["warnings"])
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)
    payload["confirm"] = {"kinds": r.json()["kinds"]}
    assert post_json(host_client, address, payload, tokens=True).status_code == 200
    w.m.refresh_from_db()
    assert w.m.scheduled_start is None and w.m.is_played  # the result stays


def facet_the_calendar_page_marks_a_played_match_as_editable(host_client, w):
    _played(w.m)
    data = host_client.get(url("calendar_data", w.t)).json()
    item = next(m for m in data["matches"] if m["id"] == w.m.pk)
    assert item["done"] and item["edit"]


# --- dragging a selection (P-C11) ---------------------------------------------------------------


def facet_a_selection_drag_with_a_stale_version_is_a_conflict_with_the_state(host_client, w):
    body = shift_body(w, [w.o], 25)
    body["matches"][0]["version"] -= 1
    r = post_json(host_client, url("calendar_shift", w.t), body, tokens=True)
    assert r.status_code == 409 and r.json()["stale"] and "state" in r.json()
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9)


def facet_a_selection_drag_is_for_one_stage_in_steps_of_five_and_needs_edit_rights(
    host_client, schedule_viewer_for, w
):
    address = url("calendar_shift", w.t)
    assert post_json(host_client, address, shift_body(w, [w.o], 7), tokens=True).status_code == 400
    assert (
        post_json(host_client, address, {"matches": [], "minutes": 5}, tokens=True).status_code
        == 400
    )
    r = post_json(schedule_viewer_for(w.t), address, shift_body(w, [w.o], 25), tokens=True)
    assert r.status_code == 403


# --- INT-3 a: the "these are published" tick only confirms (P-P3) -------------------------------


def _publish(w, *matches):
    from soccer.publish import matches as publishing

    publishing.set_visibility(w.t, [m.pk for m in matches], publishing.PUBLISH)


def facet_moving_published_matches_asks_for_the_tick_and_only_marks_them_changed(host_client, w):
    from core.models import OutboundEmail
    from core.publish.state import CHANGED

    _publish(w, w.o, w.x)
    address = url("calendar_shift", w.t)
    body = shift_body(w, [w.o, w.x], 25)
    plain = post_json(host_client, address, body, tokens=True)
    assert plain.status_code == 409
    j = plain.json()
    assert j["needs_confirm"] and j["shift"] and j["head"].startswith("Move 2 matches: ")
    assert "→" in j["head"]
    asked = post_json(
        host_client, address, {**body, "confirm": {"shift": True, "token": j["token"]}}, tokens=True
    )
    assert asked.status_code == 409 and asked.json()["published"] == 2
    w.o.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9)  # nothing written without the tick
    r = post_json(
        host_client,
        address,
        {**body, "confirm": {"shift": True, "published": True, "token": asked.json()["token"]}},
        tokens=True,
    )
    assert r.status_code == 200, r.content
    w.o.refresh_from_db()
    w.x.refresh_from_db()
    assert w.o.scheduled_start == at(w.t, 9, 25) and w.o.publish_state == CHANGED
    assert w.x.scheduled_start == at(w.t, 10, 15)
    assert not OutboundEmail.objects.exists()  # the teams are told at Publish, not by the move


def facet_moving_unpublished_matches_needs_no_tick(host_client, w):
    for m in (w.o, w.x):
        change(m, visibility="internal")
    address = url("calendar_shift", w.t)
    asked = post_json(
        host_client,
        address,
        {**shift_body(w, [w.o, w.x], 25), "confirm": {"shift": True}},
        tokens=True,
    )
    assert asked.status_code == 409 and asked.json()["published"] == 0
    confirmed = post_json(
        host_client,
        address,
        {
            **shift_body(w, [w.o, w.x], 25),
            "confirm": {"shift": True, "token": asked.json()["token"]},
        },
        tokens=True,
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
        "publish": (
            "calendar_publish",
            {"verb": "publish", "items": [{"kind": "match", "id": w.m.pk}]},
            w.m,
        ),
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
            },
            w.m,
        ),
    }


def _refuses_an_old_token(host_client, w, interview, command):
    name, payload, row = _stale_cases(w, interview)[command]
    address = url(name, w.t)
    sent = with_tokens(payload, host_client, address)  # what the page held when it was loaded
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
    response = post_json(host_client, address, sent)
    assert response.status_code == 409, response.content
    body = response.json()
    assert body["stale"] is True and "Nothing was saved" in body["message"]
    assert body["state"]["matches"] is not None  # the current calendar, so the page can catch up
    assert world() == before


@pytest.mark.parametrize("command", ["move", "shift"])
def facet_an_old_token_is_refused_with_the_state_and_nothing_is_written(
    host_client, w, interview, command
):
    _refuses_an_old_token(host_client, w, interview, command)


@pytest.mark.parametrize(
    "command", ["move", "swap", "unplace", "shift", "publish", "event_move", "move_column"]
)
def facet_every_command_refuses_an_old_token(host_client, w, interview, command):
    _refuses_an_old_token(host_client, w, interview, command)


def facet_a_race_under_the_lock_answers_in_the_one_stale_shape_with_the_state(
    host_client, w, monkeypatch
):
    """RA-S1: the service's own stale refusal (a change between the check and the lock) used to
    answer {error, errors, stale} without ``state``; it must be the same answer as check_token's."""
    from soccer.calendar import mover

    def raced(*args, **kwargs):
        raise ScheduleChangeError(
            ["A match changed since you loaded the page. Reload."], stale=True
        )

    monkeypatch.setattr(mover, "change_schedule", raced)
    r = post_json(
        host_client, url("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2), tokens=True
    )
    assert r.status_code == 409
    body = r.json()
    assert body["stale"] is True and "changed since you loaded the page" in body["message"]
    assert body["state"]["matches"] is not None


def facet_the_shift_preview_offers_the_colliding_matches_and_pulls_them_in(host_client, w):
    """The calendar's Shift preview: m shifted 50 minutes meets x (team C); the preview names x as
    one to pull along, and ``expand`` adds it until nothing new collides. Nothing is written."""
    address = url("calendar_shift", w.t)
    first = post_json(host_client, address, shift_body(w, [w.m], 50, preview=True), tokens=True)
    assert first.status_code == 200, first.content
    j = first.json()
    assert w.x.pk in j["pullable"] and [r["id"] for r in j["matches"]] == [w.m.pk]
    assert j["warnings"] and j["levels"] == {str(w.m.pk): "red"}
    clear = post_json(host_client, address, shift_body(w, [w.o], 25, preview=True), tokens=True)
    assert clear.json()["levels"][str(w.o.pk)] in ("ok", "amber")
    pulled = post_json(
        host_client, address, shift_body(w, [w.m], 50, preview=True, expand=True), tokens=True
    ).json()
    assert {r["id"] for r in pulled["matches"]} >= {w.m.pk, w.x.pk}
    assert not set(pulled["pullable"]) & {r["id"] for r in pulled["matches"]}
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def facet_the_shift_preview_never_pulls_a_match_of_another_stage(host_client, w):
    """y (D-F, another stage of the league) collides with m shifted to 09:50 (team D): it is
    reported, but never offered nor pulled in; the shift stays within m's stage."""
    other = StageFactory(league=w.league, name="Round 2", stage_type="round_robin")
    y = play(other, w.t, (9, 50), open_field(w.t), w.teams["D"], w.teams["F"])
    address = url("calendar_shift", w.t)
    for extra in ({}, {"expand": True}):
        j = post_json(
            host_client, address, shift_body(w, [w.m], 50, preview=True, **extra), tokens=True
        ).json()
        assert y.pk not in j["pullable"]
        assert y.pk not in {r["id"] for r in j["matches"]}
        assert any(w.m.code in line for line in j["warnings"])
    y.refresh_from_db()
    assert y.scheduled_start == at(w.t, 9, 50)


def facet_a_shift_beyond_two_weeks_is_refused_and_nothing_moves(host_client, w):
    before = w.m.scheduled_start
    for minutes in (10**15, -(10**15), 14 * 1440 + 5):
        r = post_json(
            host_client, url("calendar_shift", w.t), shift_body(w, [w.m], minutes), tokens=True
        )
        assert r.status_code == 400, minutes
        assert "14 days" in r.content.decode()
        w.m.refresh_from_db()
        assert w.m.scheduled_start == before


test_calendar_moves_shift_part_1 = pytest.mark.sweep(scenario("host_client", "w"))
test_calendar_moves_shift_part_2 = scenario(
    "host_client",
    "w",
    facets=[
        facet_swapping_with_a_played_match_is_a_red_confirmation,
        facet_a_played_match_taken_off_the_calendar_is_a_red_confirmation,
        facet_a_selection_drag_is_for_one_stage_in_steps_of_five_and_needs_edit_rights,
        facet_moving_unpublished_matches_needs_no_tick,
        facet_the_shift_preview_never_pulls_a_match_of_another_stage,
        facet_a_shift_beyond_two_weeks_is_refused_and_nothing_moves,
    ],
)


# one calendar command at a time: the default run keeps move and shift
test_every_calendar_command_refuses_an_old_token = pytest.mark.sweep(
    scenario("host_client", "w", facets=[facet_every_command_refuses_an_old_token])
)
