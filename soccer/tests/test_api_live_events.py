"""``POST match/events/``: the referee app's signed live events and heartbeat."""

import datetime as dt
import html
import json
import random
import threading
import uuid

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.db import connection
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.activity.page import ActivityFilter, activity_queryset
from core.models import Tournament
from core.setup.todo_rules import Value, save_rule
from soccer.api.views import MatchEventsAPIView
from soccer.models import LiveEvent, LiveState, Match, MatchCapabilityToken
from soccer.services import live_events, live_timeline
from soccer.services.live_events import late_goals, possible_double_goals, result_mismatches
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.simulated_phone import SimulatedPhone

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def minted(match):
    return mint_scorer_token(match)


@pytest.fixture
def phone(match):
    return SimulatedPhone(match.code)


@pytest.fixture
def send(client, minted):
    def send(body, status=200):
        resp = client.post(
            reverse("soccer_api:match_events"),
            data=body if isinstance(body, bytes) else json.dumps(body),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {minted[1]}",
        )
        assert resp.status_code == status, resp.content
        return resp.json()

    return send


def _statuses(ack):
    return [(r["status"], r.get("reason")) for r in ack["results"]]


def test_events_are_logged_and_move_the_live_state(send, phone, match):
    start = phone.start()
    phone.play(63)
    ack = send(phone.batch(start, phone.goal("away")))
    assert ack["type"] == "ack" and ack["ok"] is True and ack["server_time"]
    assert _statuses(ack) == [("accepted", None)] * 2
    assert ack["results"][0]["id"] == json.loads(start["payload"])["id"]
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away, state.running) == (0, 1, True)
    assert (state.game_ms, state.remaining_ms, state.seq) == (63_000, 537_000, 2)
    stored = match.live_events.get(seq=1)
    assert (stored.payload, stored.signature) == (start["payload"], start["sig"])
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)


def test_heartbeat_moves_the_clock_and_never_the_log(send, phone, match):
    assert send(phone.batch())["results"] == []
    assert not LiveState.objects.exists()  # its run is unknown
    send(phone.batch(phone.start()))
    phone.play(5)
    phone.state["home"] = 1  # unsigned
    send(phone.batch())
    state = LiveState.objects.get(match=match)
    assert (state.game_ms, state.home, state.seq) == (5_000, 0, 1)
    # One that was overtaken on the way changes nothing.
    send(
        phone.batch(
            clock={"run": phone.run, **phone.state, "game_ms": 1_000}, late=dt.timedelta(seconds=9)
        )
    )
    state.refresh_from_db()
    assert state.game_ms == 5_000


def test_repeats_are_dropped_and_a_reused_id_is_refused(send, phone):
    goal = phone.goal()
    assert _statuses(send(phone.batch(goal, goal))) == [("accepted", None), ("duplicate", None)]
    assert _statuses(send(phone.batch(goal))) == [("duplicate", None)]
    other = phone.goal(id=json.loads(goal["payload"])["id"])
    assert _statuses(send(phone.batch(other))) == [("rejected", "id_reused")]
    assert LiveEvent.objects.count() == 1


def test_a_match_keeps_only_so_many_events(send, phone, monkeypatch):
    monkeypatch.setattr(live_events, "MAX_PER_MATCH", 3)
    start, goal = phone.start(), phone.goal()
    assert _statuses(send(phone.batch(start, goal))) == [("accepted", None)] * 2
    # What still fits is kept. A phone that repeats a kept event learns that it arrived.
    more = phone.batch(start, phone.goal(), phone.goal())
    full = ("rejected", "match_full")
    assert _statuses(send(more)) == [("duplicate", None), ("accepted", None), full]
    assert _statuses(send(more)) == [("duplicate", None), ("duplicate", None), full]
    assert LiveEvent.objects.count() == 3


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores select_for_update.")
def test_two_batches_at_once_do_not_both_get_the_last_place(client, phone, minted, monkeypatch):
    """Slow: the second request has to be seen waiting for the first one's lock."""
    monkeypatch.setattr(live_events, "MAX_PER_MATCH", 1)
    counted, release = threading.Event(), threading.Event()
    follow = live_events._follow

    def held_up(*args):
        counted.set()
        release.wait(timeout=30)
        return follow(*args)

    monkeypatch.setattr(live_events, "_follow", held_up)
    acks = {}

    def post(name):
        def run():
            try:
                acks[name] = client.post(
                    reverse("soccer_api:match_events"),
                    data=json.dumps(phone.batch(phone.goal())),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {minted[1]}",
                ).json()
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    first = post("first")
    assert counted.wait(timeout=30)  # it has counted the events and still holds the lock
    second = post("second")
    second.join(timeout=1)
    assert second.is_alive()
    release.set()
    for thread in (first, second):
        thread.join(timeout=10)
    assert _statuses(acks["first"]) == [("accepted", None)]
    assert _statuses(acks["second"]) == [("rejected", "match_full")]
    assert LiveEvent.objects.count() == 1


def test_bad_events_are_refused_one_by_one(send, phone):
    good = phone.goal()
    forged = {**phone.goal(), "sig": good["sig"]}
    stranger = SimulatedPhone(phone.match_code)
    not_its_key = stranger.sign(phone.payload("clock_stop"))
    surrogate = phone.event("clock_stop")
    surrogate["payload"] = surrogate["payload"][:-1] + ', "x": "\ud800"}'
    batch = phone.batch(
        good,
        forged,
        not_its_key,
        surrogate,
        phone.event("goal", {"side": "left", "automatic": False}),
        phone.event("penalty"),
        phone.event("clock_stop", v=2),
        phone.event("clock_stop", stage="overtime"),
        phone.event("clock_stop", home=True),
        phone.event("robot_out", {"side": "home", "robot": 6}),
        phone.event("clock_stop", match_code="ELSE-1"),
        {"payload": "[" * 4000, "sig": ""},
        "text",
        phone.event("robot_out", {"side": "home", "robot": 5}),
    )
    assert _statuses(send(batch)) == [
        ("accepted", None),
        *[("rejected", "bad_signature")] * 3,
        *[("rejected", "bad_event")] * 6,
        ("rejected", "wrong_match"),
        *[("rejected", "bad_event")] * 2,
        ("accepted", None),
    ]


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("type", "data"),
    [
        ("clock_stop", {}),
        ("clock_set", {"from_game_ms": 1000, "from_remaining_ms": 599_000}),
        ("stage_change", {"from": "half_time"}),
        ("goal_removed", {"side": "home", "goal_id": None}),
        ("goal_removed", {"side": "home", "goal_id": str(uuid.uuid4())}),
        ("goals_confirmed", {"goal_ids": [str(uuid.uuid4()), str(uuid.uuid4())]}),
        ("robot_in", {"side": "away", "robot": 1}),
        ("robot_out", {"side": "away", "robot": 1, "penalty_ms": 60_000}),
        ("match_end", {"reason": "ended_early"}),
    ],
)
def test_every_other_type_is_taken_with_its_data(send, phone, type, data):
    assert _statuses(send(phone.batch(phone.event(type, data)))) == [("accepted", None)]
    assert LiveEvent.objects.get().data == data


def test_the_run_seen_first_most_recently_is_the_live_one(send, phone, match):
    send(phone.batch(phone.goal()))
    late_goal = phone.goal()
    phone.new_run()
    send(phone.batch(phone.start()))
    assert _statuses(send(phone.batch(late_goal, clock=None))) == [("accepted", None)]
    state = LiveState.objects.get(match=match)
    assert (str(state.run), state.home) == (phone.run, 0)


def test_events_out_of_order_or_late_keep_the_newest_reading(send, phone, match):
    first, second = phone.goal(), phone.goal()
    # A phone clock an hour behind: the event is 30 s old by that same clock.
    hour = dt.timedelta(hours=1)
    third = phone.goal(at=(timezone.now() - hour - dt.timedelta(seconds=30)).isoformat())
    send(phone.batch(second, third, clock=None, late=hour))
    send(phone.batch(first, clock=None))
    state = LiveState.objects.get(match=match)
    assert (state.home, state.seq) == (3, 3)
    assert 29 < (state.last_seen - state.as_of).total_seconds() < 31


@pytest.mark.sweep
@pytest.mark.parametrize(
    "change",
    [
        {"type": "x"},
        {"key": "short"},
        {"sent_at": "2026-06-30T09:14:03"},
        {"sent_at": "0001-01-01T00:00:00Z"},
        {"sent_at": "9999-12-31T23:30:00Z"},
        {"events": None},
        {"clock": {"run": "x"}},
        {"clock": 3},
    ],
)
def test_a_malformed_batch_is_invalid(send, phone, change):
    body = send(phone.batch(**change), status=422)
    assert body["reason"] == "invalid" and set(body["errors"]) == set(change)


def test_malformed_bodies_and_sizes(send, phone):
    assert send(b"{", status=422)["reason"] == "invalid"
    assert send(b'"\xff"', status=422)["reason"] == "invalid"
    assert send(phone.batch(*["x"] * 101), status=413)["reason"] == "too_large"
    assert send(b" " * (512 * 1024 + 1), status=413)["reason"] == "too_large"
    assert len(send(phone.batch(*["x"] * 100))["results"]) == 100


def _age(token, *, created, expired=True):
    MatchCapabilityToken.objects.filter(pk=token.pk).update(
        created_at=created,
        expires_at=timezone.now() + dt.timedelta(minutes=-1 if expired else 1),
    )


def test_an_expired_link_takes_events_until_its_day_ends(client, send, phone, minted):
    token, raw, _ = minted
    now = timezone.now()
    _age(token, created=now)
    send(phone.batch(phone.goal()))
    detail = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert detail.status_code == 401
    _age(token, created=now - dt.timedelta(days=1), expired=False)  # made just before midnight
    send(phone.batch())
    _age(token, created=now - dt.timedelta(days=1))
    assert send(phone.batch(), status=410)["reason"] == "closed"


def _set_archived(match, archived):
    tournament = Tournament.objects.get(pk=match.stage.league.tournament_id)
    tournament.is_archived = archived
    tournament.archived_at = timezone.now() if archived else None
    tournament.save()


def test_a_revoked_link_and_an_archived_tournament_refuse(send, phone, match, minted):
    _set_archived(match, True)
    for batch in (phone.batch(), phone.batch(phone.goal())):
        assert send(batch, status=423)["reason"] == "archived"
    MatchCapabilityToken.objects.filter(pk=minted[0].pk).update(revoked_at=timezone.now())
    assert send(phone.batch(phone.goal()), status=401)["reason"] == "unauthorized"
    assert not LiveEvent.objects.exists()


@pytest.mark.sweep
def test_an_archive_or_revoke_after_the_first_check_writes_nothing(
    send, phone, match, minted, monkeypatch
):
    check = live_events.check_events

    def meanwhile(change):
        def run(*args):
            change()
            return check(*args)

        monkeypatch.setattr(live_events, "check_events", run)

    meanwhile(lambda: _set_archived(match, True))
    send(phone.batch(phone.goal()), status=423)
    _set_archived(match, False)
    token = MatchCapabilityToken.objects.filter(pk=minted[0].pk)
    meanwhile(lambda: token.update(revoked_at=timezone.now()))
    send(phone.batch(phone.goal()), status=401)
    assert not LiveEvent.objects.exists()


def test_rate_limited_says_when_to_retry(rf):
    request = rf.post(reverse("soccer_api:match_events"))
    request.limited = True
    resp = MatchEventsAPIView.as_view()(request)
    assert (resp.status_code, resp["Retry-After"]) == (429, "60")


@pytest.mark.sweep
def test_a_minute_of_heartbeats_and_events_stays_under_the_limit(send, phone):
    for _ in range(30):  # one every 2 s
        send(phone.batch())
        send(phone.batch(phone.goal()))


def test_every_event_is_logged_and_only_the_goals_show_unasked(
    send, phone, match, minted, tournament
):
    goals = [phone.start(), phone.goal(), phone.goal()]
    ids = [json.loads(event["payload"])["id"] for event in goals[1:]]
    confirmed = phone.event("goals_confirmed", {"goal_ids": ids})
    send(phone.batch(*goals, confirmed, phone.event("clock_stop")))
    send(phone.batch())  # a heartbeat is no change
    logged = LogEntry.objects.get_for_model(LiveEvent)
    assert logged.count() == 5
    *_, entry = shown = (activity_queryset(tournament, ActivityFilter()) & logged).order_by("-pk")
    assert [e.changes_dict["type"][1] for e in shown] == ["goals_confirmed", "goal", "goal"]
    asked = activity_queryset(tournament, ActivityFilter(categories=("game_state",)))
    assert {e.changes_dict["type"][1] for e in asked} == {"clock_start", "clock_stop"}
    assert entry.actor_id == minted[2].pk
    assert entry.changes_dict["type"][1] == "goal"
    assert entry.changes_dict["key"][1] == phone.key
    assert (entry.changes_dict["home"][1], entry.changes_dict["away"][1]) == ("1", "0")
    assert entry.additional_data["tournament_id"] == match.stage.league.tournament_id
    assert entry.additional_data["via_token"]["match"] == match.code
    assert entry.additional_data["category"] == "gameplay"


def test_late_events_that_disagree_with_the_result_become_a_todo(
    send, phone, match, tournament, host_client
):
    send(phone.batch(phone.goal()))
    report_match(match, 1, 0)
    assert result_mismatches(tournament) == []
    send(phone.batch(phone.goal("away")))
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (1, 0)
    [found] = result_mismatches(tournament)
    assert (found.pk, found.live_home, found.live_away) == (match.pk, 1, 1)
    page = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert f"Check the result of match {match.code}" in page.content.decode()
    # Deciding anew settles it, whichever score the organizer keeps.
    report_match(match, 1, 0)
    assert result_mismatches(tournament) == []


@pytest.mark.sweep
def test_late_events_that_agree_and_early_ones_that_do_not_are_no_todo(
    send, phone, match, tournament
):
    send(phone.batch(phone.goal()))
    report_match(match, 5, 0)  # corrected on the phone before it was sent
    assert result_mismatches(tournament) == []
    report_match(match, 2, 0)
    send(phone.batch(phone.goal()))
    assert result_mismatches(tournament) == []
    # An older event that comes last brings no newer score.
    older, newest = phone.goal(), phone.goal()
    send(phone.batch(newest))
    report_match(match, 1, 0)
    assert _statuses(send(phone.batch(older))) == [("accepted", None)]
    assert result_mismatches(tournament) == []


def test_a_goal_overtaken_by_a_heartbeat_keeps_the_newer_clock(send, phone, match):
    send(phone.batch(phone.start()))
    goal = phone.batch(phone.goal())
    phone.play(5)
    send(phone.batch())
    heard = LiveState.objects.get(match=match).last_seen
    send(goal)
    state = LiveState.objects.get(match=match)
    assert (state.home, state.game_ms, state.last_seen) == (1, 5000, heard)


@pytest.mark.parametrize(("start_seen", "beats"), [(True, 5), (False, 40)])
def test_the_game_time_stays_within_100_ms_of_the_phone(start_seen, beats):
    """Whole seconds, slow deliveries now and then, and a phone whose clock is 37 s off."""
    rng, ms = random.Random(1), dt.timedelta(milliseconds=1)
    began = dt.datetime(2026, 7, 1, 10, tzinfo=dt.UTC)
    phone_ahead = dt.timedelta(seconds=37)
    state = LiveState(running=False, game_stage="first_half", game_ms=0, remaining_ms=600_000)
    errors = []
    for beat in range(0 if start_seen else 1, 100):
        sent = began + beat * 2310 * ms
        now = sent + rng.choice((20, 25, 40, 400)) * ms
        game_ms = beat * 2310 // 1000 * 1000
        reading = {
            "game_stage": "first_half",
            "game_ms": game_ms,
            "remaining_ms": 600_000 - game_ms,
            "running": True,
        }
        told = sent + phone_ahead
        live_events.set_clock(state, reading, at=told, sent_at=told, now=now)
        errors.append(abs(state.game_ms + (now - state.as_of) / ms - (now - began) / ms))
    assert max(errors[beats:]) < 100


@pytest.mark.sweep
def test_a_heartbeat_does_not_change_the_score(send, phone, match):
    send(phone.batch(phone.start()))
    refused = {**phone.goal(), "sig": "A" * 86}
    phone.play(5)
    assert _statuses(send(phone.batch(refused))) == [("rejected", "bad_signature")]
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away, state.game_ms) == (0, 0, 5000)


def _goal_id(event):
    return json.loads(event["payload"])["id"]


def _goals(phone, *goals):
    """Goals of ``(side, seconds after the first)``."""
    start = timezone.now()
    return [
        phone.goal(side, at=(start + dt.timedelta(seconds=after)).isoformat())
        for side, after in goals
    ]


def _open_pairs(tournament):
    return [
        (str(first.event_id), str(second.event_id))
        for first, second in possible_double_goals(tournament)
    ]


def test_two_quick_goals_are_a_todo_until_the_referee_confirms(
    send, phone, match, tournament, host_client
):
    first, other, second = _goals(phone, ("home", 0), ("away", 1), ("home", 5))
    batch = phone.batch(first, other, second)
    send(batch)
    send(batch)  # a resend is no second goal
    pair = [_goal_id(first), _goal_id(second)]
    assert _open_pairs(tournament) == [tuple(pair)]
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away) == (2, 1)  # both count
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    title = f"Check two goals in match {match.code}"
    assert title in host_client.get(dashboard).content.decode()

    send(phone.batch(phone.event("match_end", {"reason": "time"})))
    send(phone.batch(phone.event("goals_confirmed", {"goal_ids": pair})))
    assert _open_pairs(tournament) == []
    assert title not in host_client.get(dashboard).content.decode()


@pytest.mark.sweep
@pytest.mark.parametrize("removed", [0, 1])
def test_removing_either_goal_settles_the_pair(send, phone, tournament, removed):
    goals = _goals(phone, ("home", 0), ("home", 2))
    send(phone.batch(*goals))
    assert len(_open_pairs(tournament)) == 1
    phone.state["home"] -= 1
    data = {"side": "home", "goal_id": _goal_id(goals[removed])}
    send(phone.batch(phone.event("goal_removed", data)))
    assert _open_pairs(tournament) == []


@pytest.mark.sweep
def test_after_a_removal_the_goals_left_are_compared(send, phone, tournament):
    first, middle, last = _goals(phone, ("home", 0), ("home", 2), ("home", 4))
    send(phone.batch(first, middle, last))
    ids = [_goal_id(goal) for goal in (first, middle, last)]
    assert _open_pairs(tournament) == [(ids[0], ids[1]), (ids[1], ids[2])]
    send(phone.batch(phone.event("goal_removed", {"side": "home", "goal_id": ids[1]})))
    assert _open_pairs(tournament) == [(ids[0], ids[2])]


@pytest.mark.sweep
def test_goals_that_are_no_double_count(send, phone, tournament):
    send(phone.batch(*_goals(phone, ("home", 0), ("away", 1), ("home", 5.001))))
    automatic = {"side": "away", "automatic": True}
    send(phone.batch(phone.event("goal", automatic), phone.event("goal", automatic)))
    assert _open_pairs(tournament) == []


@pytest.mark.sweep
def test_a_replayed_match_drops_the_pairs_of_the_old_run(send, phone, tournament):
    send(phone.batch(*_goals(phone, ("home", 0), ("home", 1))))
    assert len(_open_pairs(tournament)) == 1
    phone.new_run()
    send(phone.batch(phone.start()))
    assert _open_pairs(tournament) == []


@pytest.fixture
def live(client, minted, match):
    """The ``live`` part of the match details, as a phone with the link reads it."""

    def live():
        auth = f"Bearer {minted[1]}"
        resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=auth)
        assert resp.status_code == 200
        body = resp.json()
        # Without these the app sends no events, or cannot name the tournament it switches to.
        assert body["live_events"] == 1
        assert body["tournament_name"] == match.stage.league.tournament.name
        return body["live"]

    return live


def _take_over(live, match_code):
    """A second phone goes on from ``live``: ``(phone, its first event)``."""
    second = SimulatedPhone(match_code)
    second.state = {name: live[name] for name in second.state}
    came_from = {f"from_{name}": live[name] for name in ("key", "run", "seq")}
    return second, second.event("takeover", {**came_from, "robots_out": live["robots_out"]})


def test_a_second_phone_goes_on_with_the_match(send, live, phone, match):
    assert live() is None
    robot = {"side": "home", "robot": 2}
    events = [phone.start(), phone.goal()]
    phone.play(30)
    events += [
        phone.event("robot_out", {**robot, "penalty_ms": 60_000}),
        phone.event("robot_out", {"side": "away", "robot": 1}),
        phone.event("robot_out", {"side": "away", "robot": 2}),
        phone.event("robot_in", {"side": "away", "robot": 2}),
    ]
    send(phone.batch(*events))
    LiveState.objects.update(
        as_of=F("as_of") - dt.timedelta(seconds=4), last_seen=F("last_seen") - dt.timedelta(hours=1)
    )

    left = live()
    age, silent = left.pop("age_ms"), left.pop("last_seen_ms")
    assert 4000 <= age < 60_000
    assert 3_600_000 <= silent < 3_660_000
    out = [
        {**robot, "game_ms": 30_000, "penalty_ms": 60_000},
        {"side": "away", "robot": 1, "game_ms": 30_000, "penalty_ms": None},
    ]
    assert left == {
        "key": phone.key,
        "run": phone.run,
        "seq": 6,
        **phone.state,
        "robots_out": out,
    }

    second, takeover = _take_over(left, match.code)
    second.play(10)
    # The first phone is back: logged, but the match is the second phone's now.
    late = phone.goal("away")
    assert _statuses(send(second.batch(takeover))) == [("accepted", None)]
    assert _statuses(send(phone.batch(late))) == [("accepted", None)]
    assert (live()["key"], live()["home"], live()["away"]) == (second.key, 1, 0)
    assert live()["robots_out"] == out

    send(second.batch(second.event("robot_in", robot)))
    assert live()["robots_out"] == out[1:]
    second.state.update(stage="full_time", running=False)
    send(second.batch(second.event("match_end", {"reason": "time"})))
    assert (live()["stage"], live()["robots_out"]) == ("full_time", [])
    report_match(match, 1, 0)
    assert live() is None


def test_a_second_phone_gets_the_clock_of_the_last_heartbeat(send, live, phone, match):
    """The app subtracts its ``game_ms`` from the times of the robots off the field."""
    send(phone.batch(phone.start()))
    now = timezone.now()
    LiveState.objects.update(
        game_ms=999,  # corrected within a second
        remaining_ms=599_001,
        as_of=now - dt.timedelta(milliseconds=90_300),
        last_seen=now - dt.timedelta(seconds=20),
    )
    left = live()
    assert (left["game_ms"], left["remaining_ms"]) == (71_000, 529_000)
    assert 20_200 <= left["age_ms"] < 25_000


def test_a_goal_that_a_replaced_phone_sends_late_is_a_todo_with_a_timeline(
    send, live, phone, match, tournament, host_client
):
    send(phone.batch(phone.start(), phone.goal()))
    phone.play(200)
    late = phone.goal()
    second, takeover = _take_over(live(), match.code)
    send(second.batch(takeover, second.goal("away")))
    assert late_goals(tournament) == []

    send(phone.batch(late))
    assert late_goals(tournament) == [match]  # the referee can still add it
    send(second.batch(second.event("match_end", {"reason": "time"})))
    report_match(match, 1, 1)
    assert late_goals(tournament) == [match]
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    title = f"A goal of match {match.code} arrived late"
    text = html.unescape(host_client.get(dashboard).content.decode())
    assert title in text
    assert f"Goal for {match.home_team} at 3:20 on the match clock" in text
    save_rule(tournament, "late_goal", Value(number=600), by=None)  # 10 minutes after it arrived
    assert title not in html.unescape(host_client.get(dashboard).content.decode())

    page = host_client.get(reverse("soccer:match_edit", args=[tournament.slug, match.number]))
    home, away = match.home_team, match.away_team
    assert [
        (moment.text, moment.home, moment.away, moment.phone, bool(moment.arrived))
        for moment in page.context["timeline"]
    ] == [
        ("Start", 0, 0, 1, False),
        (f"Goal for {home}", 1, 0, 1, False),
        (f"Goal for {home}", 2, 0, 1, True),
        ("Phone 2 takes over", 1, 0, 2, False),
        (f"Goal for {away}", 1, 1, 2, False),
        ("Full time", 1, 1, 2, False),
        ("Result saved", 1, 1, None, False),
    ]
    assert "late from phone 1" in page.content.decode()

    report_match(match, 2, 1)
    assert late_goals(tournament) == []
    # One more, which nobody can have known about when that result was saved. This phone's clock
    # is behind the other's; the timeline keeps the order of the two phones.
    send(phone.batch(phone.goal(at=(timezone.now() + dt.timedelta(hours=1)).isoformat())))
    [found] = late_goals(tournament)
    assert len(found.late_goals) == 1
    assert [moment.phone for moment in live_timeline.timeline(match)] == [1] * 4 + [2] * 3 + [None]


def test_a_phone_that_was_offline_from_the_start_does_not_take_the_match_back(
    send, phone, match, tournament
):
    """The referee started again on another phone, which has no takeover then."""
    before = (timezone.now() - dt.timedelta(minutes=9)).isoformat()
    second = SimulatedPhone(match.code)
    send(second.batch(second.start(), second.goal("away")))
    send(phone.batch(phone.start(at=before), phone.goal(at=before)))
    send(phone.batch(phone.goal(at=before)))
    state = LiveState.objects.get(match=match)
    assert (state.key, state.home, state.away) == (second.key, 0, 1)
    [found] = late_goals(tournament)
    assert len(found.late_goals) == 2
    assert [(m.text, m.phone, bool(m.arrived)) for m in live_timeline.timeline(match)] == [
        ("Start", 1, False),
        (f"Goal for {match.home_team}", 1, True),
        (f"Goal for {match.home_team}", 1, True),
        ("Phone 2 starts", 2, False),
        (f"Goal for {match.away_team}", 2, False),
    ]


@pytest.mark.sweep
def test_a_late_goal_that_was_removed_is_no_todo(send, live, phone, match, tournament):
    send(phone.batch(phone.start(), phone.goal()))
    late = phone.goal()
    phone.state["home"] -= 1
    removal = phone.event("goal_removed", {"side": "home", "goal_id": _goal_id(late)})
    second, takeover = _take_over(live(), match.code)
    send(second.batch(takeover))
    send(phone.batch(late, removal))
    assert late_goals(tournament) == []
    # Of a goal that both phones know, the removal alone is news.
    phone.state["home"] -= 1
    send(phone.batch(phone.event("goal_removed", {"side": "home", "goal_id": None})))
    [found] = late_goals(tournament)
    assert [event.type for event in found.late_goals] == ["goal_removed"]
    # The newest arrival is last, whatever its number: a dismissed to-do has to come back.
    first, then = phone.goal(), phone.goal()
    send(phone.batch(then))
    send(phone.batch(first))
    [found] = late_goals(tournament)
    assert str(found.late_goals[-1].event_id) == _goal_id(first)
    # A match that is played again from the start leaves all of it behind.
    second.new_run()
    send(second.batch(second.start()))
    assert late_goals(tournament) == []


def test_a_takeover_is_in_the_audit_log(send, live, phone, match):
    send(phone.batch(phone.start()))
    second, takeover = _take_over(live(), match.code)
    send(second.batch(takeover))
    entry = LogEntry.objects.get_for_model(LiveEvent).get(additional_data__category="gameplay")
    assert entry.changes_dict["type"][1] == "takeover"
    assert entry.changes_dict["key"][1] == second.key


@pytest.mark.sweep
@pytest.mark.parametrize(
    "wrong",
    [
        {"from_key": "short"},
        {"from_run": None},
        {"from_seq": 0},
        {"robots_out": None},
        {"robots_out": [None]},
        {"robots_out": [{"side": "home", "robot": 1, "penalty_ms": None}]},
        {"robots_out": [{"side": "home", "robot": 1, "game_ms": 0, "penalty_ms": -1}]},
        {"robots_out": [{"side": "home", "robot": 1, "game_ms": 0, "penalty_ms": None}] * 11},
    ],
)
def test_a_takeover_names_what_it_continues(send, phone, wrong):
    data = {"from_key": phone.key, "from_run": phone.run, "from_seq": 1, "robots_out": []}
    batch = phone.batch(phone.event("takeover", data), phone.event("takeover", {**data, **wrong}))
    assert _statuses(send(batch)) == [("accepted", None), ("rejected", "bad_event")]


def test_double_goals_stay_a_todo_through_takeovers(send, live, phone, match, tournament):
    first, second = _goals(phone, ("home", 0), ("home", 1))
    send(phone.batch(first, second))
    pair = (_goal_id(first), _goal_id(second))
    for _ in range(2):
        other, takeover = _take_over(live(), match.code)
        send(other.batch(takeover))
        assert _open_pairs(tournament) == [pair]
    # Goals of two phones are not compared with each other.
    send(other.batch(other.goal()))
    assert _open_pairs(tournament) == [pair]
    other.new_run()
    send(other.batch(other.start()))
    assert _open_pairs(tournament) == []


@pytest.mark.sweep
@pytest.mark.parametrize("ids", [None, [], ["x", "y"], [str(uuid.uuid4())]])
def test_a_confirmation_names_two_goals(send, phone, ids):
    event = phone.event("goals_confirmed", {"goal_ids": ids})
    assert _statuses(send(phone.batch(event))) == [("rejected", "bad_event")]
