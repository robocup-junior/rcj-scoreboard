"""Game controllers' live updates (contract v1):
the POST, the live state, the soccer final, and the host's page."""

import datetime as dt
import json
import uuid

import django_ratelimit.core
import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageRoundFactory,
    TeamFactory,
)
from soccer.api.auth import LIVE_RATE, LIVE_TOKEN_RATE
from soccer.models import ControllerUpdate, LiveFeedToken, LiveState, Match
from soccer.publish.matches import set_visibility
from soccer.services import live_feed, live_push, live_teams
from soccer.services.live_events import possible_double_goals, set_clock
from soccer.services.live_feed import MAX_BODY, confirm_final
from soccer.services.live_timeline import timeline
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_controller import BASE, URL, body, mint, send, staged_then_confirmed
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.simulated_phone import SimulatedPhone
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def feed(tournament, host):
    return mint(tournament, host)


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


# --- Authentication -----------------------------------------------------------------------


def test_a_live_token_is_accepted(client, feed, match):
    response = send(client, feed[1], body(match, score={"home": 1, "away": 0}))
    assert response.status_code == 202
    assert response.json() == {"ok": True, "subject": match.code, "status": "applied"}
    feed[0].refresh_from_db()
    assert feed[0].last_used_at is not None


def test_expired_revoked_or_wrong_secret_tokens_are_refused(client, tournament, host, match):
    expired = LiveFeedToken.mint(
        tournament=tournament, created_by=host, label="old", ttl=dt.timedelta(hours=-1)
    )
    revoked = mint(tournament, host)
    revoked[0].revoked_at = BASE
    revoked[0].save(update_fields=["revoked_at"])
    selector = mint(tournament, host)[1].split(".")[0]
    for secret in (expired[1], revoked[1], f"{selector}.wrong", "no-dot"):
        response = send(client, secret, body(match))
        assert response.status_code == 401, secret
        assert response.json() == {"ok": False, "reason": "unauthorized"}
    assert not ControllerUpdate.objects.exists()


def test_a_token_stops_working_when_its_minter_is_no_longer_host(client, tournament, match):
    former = make_caller("host", tournament)
    _, secret = mint(tournament, former)
    assert send(client, secret, body(match)).status_code == 202
    TournamentMembership.objects.get(user=former, tournament=tournament).delete()
    assert send(client, secret, body(match, 2)).status_code == 401


@pytest.mark.parametrize("limit", ["league", "field"])
def test_a_limited_token_cannot_post_for_another_league_or_field(
    client, tournament, host, match, limit
):
    own = {"league": LeagueFactory, "field": FieldFactory}[limit](tournament=tournament)
    _, secret = mint(tournament, host, **{limit: own})
    response = send(client, secret, body(match))
    assert response.status_code == 403
    assert "subject" in response.json()["errors"]
    assert not ControllerUpdate.objects.exists()


def test_an_unpublished_match_looks_like_a_missing_one(client, feed, stage):
    hidden = MatchFactory(stage=stage, visibility="internal")
    missing = body(hidden)
    missing["subject"]["match_id"] = 0
    absent = send(client, feed[1], missing)
    assert absent.status_code == 404
    for match in (hidden, MatchFactory()):  # internal here, published in another tournament
        response = send(client, feed[1], body(match))
        assert (response.status_code, response.json()) == (404, absent.json())
    assert not ControllerUpdate.objects.exists()
    assert not LiveState.objects.exists()


def test_an_archived_tournament_refuses_updates(client, tournament, feed, match):
    tournament.is_archived = True
    tournament.save()
    assert send(client, feed[1], body(match)).status_code == 423
    assert not ControllerUpdate.objects.exists()


def test_cors_preflight_and_wrong_method(client):
    preflight = client.options(URL)
    assert preflight.status_code == 204
    assert preflight["Access-Control-Allow-Origin"]
    assert "authorization" in preflight["Access-Control-Allow-Headers"].lower()
    assert client.get(URL).status_code == 405


# --- Checking the body --------------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("key", "change"),
    [
        ("v", {"v": 2}),
        ("event_id", {"event_id": "test-gc-9f0c-7"}),  # the suffix is not the seq
        ("state", {"state": "halftime"}),
        ("clock", {"clock": {"elapsed_s": -1}}),
        ("clock", {"clock": {"elapsed_s": 10**6}}),  # game_ms is an int32
        ("score", {"score": {"home": "2", "away": 1}}),
        ("score", {"score": {"home": 32768, "away": 1}}),  # home and away are smallints
        ("seq", {"seq": 2**63, "event_id": f"test-gc-9f0c-{2**63}"}),
        ("sent_at", {"sent_at": "2026-13-01T00:00:00Z"}),
        ("sent_at", {"sent_at": "0001-01-01T00:00:00+14:00"}),  # before year 1 in UTC
        ("sent_at", {"sent_at": "0001-01-01T00:00:00Z"}),  # Go's time that was never set
        ("__all__", {"source": "gc\x00"}),
        ("subject", {"subject": {"match_code": "SSL#1:07"}}),
        ("subject", {"subject": {"match_id": 1, "home": 2, "away": 2}}),
        ("subject", {"subject": {"match_id": 1, "home": "2", "away": 3}}),
    ],
)
def test_a_malformed_body_has_its_error(key, change):
    assert set(live_feed.parse(body(None) | change)[1]) == {key}


@pytest.mark.sweep
@pytest.mark.parametrize("value", [{"y\x00": 1}, "\ud800", float("nan"), float("inf")])
def test_what_the_database_cannot_store_is_refused_anywhere_in_the_body(client, feed, value):
    assert send(client, feed[1], body(None) | {"detail": {"x": [value]}}).status_code == 400


@pytest.mark.sweep
def test_a_deeply_nested_body_is_refused(client, feed):
    nested = json.dumps(body(None))[:-1] + ', "detail": ' + "[" * 30_000 + "]" * 30_000 + "}"
    assert len(nested) < MAX_BODY  # past the size check, into the parser's recursion limit
    assert send(client, feed[1], nested).status_code == 400


def test_not_json_and_too_large_bodies_are_refused(client, feed):
    refused = send(client, feed[1], body(None) | {"state": "halftime"})
    assert (refused.status_code, refused.json()["ok"]) == (400, False)
    assert set(refused.json()["errors"]) == {"state"}
    assert send(client, feed[1], "{not json").status_code == 400
    assert (
        send(
            client, feed[1], json.dumps(body(None) | {"detail": {"x": "y" * MAX_BODY}})
        ).status_code
        == 400
    )
    assert not ControllerUpdate.objects.exists()


# --- Idempotency and order ----------------------------------------------------------------


@pytest.mark.parametrize("final", [False, pytest.param(True, marks=pytest.mark.sweep)])
def test_a_replay_is_a_duplicate_while_the_match_is_published(
    client, feed, match, tournament, final
):
    payload = body(match, final=final)
    first = send(client, feed[1], payload)
    again = send(client, feed[1], payload)
    assert first.json()["status"] == "applied"
    assert again.status_code == 202
    assert again.json() == {"ok": True, "subject": match.code, "status": "duplicate"}
    assert ControllerUpdate.objects.count() == (2 if final else 1)

    set_visibility(tournament, [match.pk], "unpublish")
    assert send(client, feed[1], payload).status_code == 404
    # A controller can also reuse the same event id for a different match.
    other = MatchFactory(stage=match.stage)
    assert send(client, feed[1], body(other, final=final)).json()["subject"] is None


def test_an_older_update_is_not_shown(client, feed, match):
    send(client, feed[1], body(match, 5, score={"home": 2, "away": 0}))
    late = send(client, feed[1], body(match, 3, score={"home": 1, "away": 0}))
    # Another device on the same match whose update was sent before the shown one.
    other = send(client, feed[1], body(match, 4, session="b2", score={"home": 0, "away": 0}))
    assert late.json()["status"] == "stale"
    assert other.json()["status"] == "stale"
    # The older update of the same session is not kept; the other session keeps its row.
    assert ControllerUpdate.objects.count() == 2
    shown = ControllerUpdate.objects.filter(
        match=match, status=ControllerUpdate.Status.APPLIED
    ).get()
    assert shown.seq == 5 and shown.score == {"home": 2, "away": 0}
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away) == (2, 0)


# --- The soccer final ---------------------------------------------------------------------


def test_a_final_waits_for_the_host_and_then_saves_the_result(client, feed, match, host):
    response = send(
        client,
        feed[1],
        body(match, final=True, state="finished", score={"home": 2, "away": 1}),
    )
    assert response.json() == {
        "ok": True,
        "subject": match.code,
        "status": "applied",
        "final": "staged",
    }
    match = staged_then_confirmed(match, host)
    assert (match.status, match.home_goals, match.away_goals) == (Match.Status.COMPLETED, 2, 1)
    assert match.reported_by == host
    assert (
        ControllerUpdate.objects.get(is_final=True).final_state == ControllerUpdate.Final.CONFIRMED
    )


def test_a_final_with_the_sides_swapped_saves_the_scoreboards_sides(client, feed, match, host):
    payload = body(match, swap=True, final=True, state="finished", score={"home": 3, "away": 0})
    assert send(client, feed[1], payload).json()["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (0, 3)


def _public(match):
    (state,) = live_push.states_of(match.stage.league.tournament)
    return state["teams"], state["home"], state["away"]


@pytest.fixture
def carol(match):
    return TeamFactory(league=match.stage.league, name="Carol")


def test_a_new_team_counts_once_the_controller_or_an_organizer_says_so(
    client, host_client, tournament, feed, match, pushed, carol
):
    """The planned team was wrong and is changed during the match."""
    old, away = match.home_team, match.away_team
    score = {"score": {"home": 2, "away": 1}}
    loaded = [body(match, seq, **score) for seq in range(1, 6)]
    send(client, feed[1], loaded[0])
    match.home_team = carol
    match.save()
    late = send(client, feed[1], loaded[1]).json()
    assert late == {"ok": True, "subject": match.code, "status": "other_teams"}
    # No goal of the old team stands next to the new one's name.
    assert _public(match) == ([old.name, away.name], 2, 1)

    # The operator takes the change over.
    assert send(client, feed[1], body(match, 3, **score)).json()["status"] == "applied"
    assert _public(match) == (None, 2, 1)
    changes = [e.changes_dict for e in LogEntry.objects.get_for_object(match)]
    assert {"teams in the live score": [f"{old} vs {away}", f"Carol vs {away}"]} in changes

    # Another machine still sends the old ids, and nobody is there: an organizer says it.
    other = [line | {"event_id": f"b-{line['seq']}"} for line in loaded[3:]]
    assert send(client, feed[1], other[0]).json()["status"] == "other_teams"
    (row,) = host_client.get(page(tournament)).context["live"]
    assert row["differs"]
    data = {"action": "show_teams", "item": row["state"].pk, "token": row["token"], "planned": "1"}
    host_client.post(page(tournament), data)
    assert _public(match) == (None, 2, 1)
    # The next update does not take it back, and tells the operator.
    answer = send(client, feed[1], other[1]).json()
    assert (answer["status"], answer["shown"]) == ("applied", {"home": carol.pk, "away": away.pk})
    assert _public(match) == (None, 2, 1)
    assert host_client.post(page(tournament), data).status_code == 409  # from the old page


def test_other_teams_than_planned_play_in_the_live_score_only(
    client, host_client, feed, match, host, pushed, carol
):
    """The operator picked another team; the plan stays."""
    home, away = match.home_team, match.away_team
    score = {"score": {"home": 3, "away": 1}}
    subject = {"subject": {"match_id": match.pk, "home": away.pk, "away": carol.pk}}
    answer = send(client, feed[1], body(match, 1, **score) | subject).json()
    assert answer["status"] == "other_teams"
    assert _public(match) == (["Carol", away.name], 1, 3)
    match.refresh_from_db()
    assert (match.home_team, match.away_team) == (home, away)
    # Only teams of the match's league.
    stranger = {"subject": subject["subject"] | {"away": TeamFactory().pk}}
    assert send(client, feed[1], body(match, 2, **score) | stranger).status_code == 404

    final = body(match, 3, final=True, state="finished", **score) | subject
    assert send(client, feed[1], final).json()["final"] == "staged"
    (row,) = host_client.get(page(match.stage.league.tournament)).context["staged"]
    assert row["played"] == f"Carol vs {away}"
    assert row["choices"] == [(True, 1, 3)]
    # Never by itself: the button says which teams get the goals.
    assert not confirm_final(row["item"], host=host)
    act(host_client, "confirm", row["item"], turned="1")
    match.refresh_from_db()
    assert (match.home_team, match.home_goals, match.away_goals) == (home, 1, 3)


def test_saying_who_plays_leaves_a_final_of_other_teams_alone(client, feed, match, host, carol):
    away = match.away_team
    end = {"final": True, "state": "finished", "score": {"home": 3, "away": 0}}
    carols = {"subject": {"match_id": match.pk, "home": carol.pk, "away": away.pk}}
    send(client, feed[1], body(match, 1, session="a", **end) | carols)
    send(client, feed[1], body(match, 2, session="b", swap=True, **end))
    dave = TeamFactory(league=match.stage.league, name="Dave")
    state = LiveState.objects.get(match=match)
    assert state.teams == (match.home_team_id, away.pk)  # the other way round than b sends them
    live_teams.show(state, (dave.pk, away.pk), host=host)
    first, second = ControllerUpdate.objects.filter(is_final=True).order_by("sent_at")
    assert (first.teams, second.teams) == ((carol.pk, away.pk), (away.pk, dave.pk))


def test_an_organizer_chooses_the_way_round_for_two_new_teams(client, feed, match, host, carol):
    final = body(match, final=True, state="finished", score={"home": 2, "away": 0})
    send(client, feed[1], final)
    match.home_team, match.away_team = carol, TeamFactory(league=match.stage.league)
    match.save()
    event = ControllerUpdate.objects.get(is_final=True)
    assert live_feed.final_choices(event) == [(False, 2, 0), (True, 0, 2)]
    assert confirm_final(event, host=host, turned=True)
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (0, 2)


@pytest.mark.parametrize("asked", [True, False])
def test_changing_the_teams_asks_whether_the_live_score_follows(
    client, host_client, tournament, feed, match, pushed, carol, asked
):
    for team in (carol, match.home_team, match.away_team):
        StageEntryFactory(stage=match.stage, team=team)
    set_visibility(tournament, [match.pk], "publish")
    match.refresh_from_db()
    old, away = match.home_team, match.away_team
    score = {"score": {"home": 2, "away": 1}}
    loaded = [body(match, seq, **score) for seq in (1, 2)]
    send(client, feed[1], loaded[0])
    url = reverse("soccer:match_teams", args=[tournament.slug, match.number])
    picks = {"home_team": carol.pk, "away_team": away.pk, "version": match.version}
    assert host_client.post(url, picks).context["asks_live"]
    picks |= {"confirm": "1"} | ({"show_live": "1"} if asked else {})
    host_client.post(url, picks)
    # The public still sees the old team in the match, and the controller goes on with it.
    assert send(client, feed[1], loaded[1]).json()["status"] == "applied"
    assert _public(match) == (None, 2, 1)
    set_visibility(tournament, [match.pk], "publish")
    assert _public(match) == (None if asked else [old.name, away.name], 2, 1)


@pytest.mark.parametrize("pick", ["another team", "no team"])
def test_a_round_not_paired_yet_asks_about_the_live_score_only_for_a_new_team(
    client, host_client, tournament, feed, match, carol, pick
):
    # Teams set by hand before the round is paired: the question about Generate and the one
    # about the live score share a page. An emptied seat leaves nothing to show live.
    match.stage.stage_type = "swiss"
    match.stage.save()
    match.stage_round = StageRoundFactory(stage=match.stage, index=2, paired_at=None)
    match.home_placeholder = match.away_placeholder = "Round 2 pairing"
    match.save()
    for team in (carol, match.home_team, match.away_team):
        StageEntryFactory(stage=match.stage, team=team)
    send(client, feed[1], body(match, 1, score={"home": 2, "away": 1}))
    url = reverse("soccer:match_teams", args=[tournament.slug, match.number])
    home = carol.pk if pick == "another team" else ""
    picks = {"home_team": home, "away_team": match.away_team_id, "version": match.version}

    context = host_client.post(url, picks).context

    assert context["unpaired_round"] == 2
    assert context["asks_live"] == (pick == "another team")


def test_the_score_follows_teams_that_an_organizer_swaps(client, feed, match, host, pushed):
    score = {"score": {"home": 2, "away": 1}}
    loaded = [body(match, seq, **score) for seq in (1, 2)]
    loaded.append(body(match, 3, final=True, state="finished", **score))
    send(client, feed[1], loaded[0])
    match.home_team, match.away_team = match.away_team, match.home_team
    match.save()
    assert send(client, feed[1], loaded[1]).json()["status"] == "applied"
    assert _public(match) == (None, 1, 2)
    assert not match.live_events.filter(type="goal_removed").exists()
    send(client, feed[1], loaded[2])
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (1, 2)


def test_a_result_entered_by_hand_during_the_match_stays(client, feed, match, pushed):
    send(client, feed[1], body(match, 1, score={"home": 2, "away": 0}))
    report_match(match, 1, 0)
    answer = send(client, feed[1], body(match, 2, swap=True, score={"home": 0, "away": 3})).json()
    assert answer["result"] == {"home": 0, "away": 1}  # on the controller's sides
    assert "result" in send(client, feed[1], body(match, 3, final=True, state="finished")).json()
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (1, 0)
    assert _public(match)[1:] == (2, 0)


def test_the_referees_result_wins_over_a_feed_final(client, feed, match, host):
    payload = body(match, final=True, state="finished", score={"home": 2, "away": 1})
    assert send(client, feed[1], payload).json()["final"] == "staged"
    report_match(match, 0, 0)  # the referee's submission, after the feed's final
    event = ControllerUpdate.objects.get(is_final=True)
    assert not confirm_final(event, host=host)
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (0, 0)
    event.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.STAGED
    assert "already has a result" in event.final_note


# --- The host's page ----------------------------------------------------------------------


def page(tournament):
    return reverse("tournament:live_feed", kwargs={"slug": tournament.slug})


def act(host_client, action, row, **data):
    """The host's click on ``row``, as their page showed it."""
    data |= {"action": action, "item": row.pk, "token": row.decision_token}
    return host_client.post(page(row.tournament), data)


def test_minting_shows_the_secret_once(host_client, tournament):
    response = host_client.post(
        page(tournament), {"action": "mint", "label": "Field A GC", "hours": "48"}
    )
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    secret = response.context["new_secret"]
    token = LiveFeedToken.objects.get(label="Field A GC")
    assert secret in response.content.decode()
    assert token.verify_secret(secret.split(".", 1)[1])
    assert secret not in host_client.get(page(tournament)).content.decode()


def test_revoking_stops_the_token(host_client, client, tournament, feed, match):
    host_client.post(page(tournament), {"action": "revoke", "token": feed[0].pk})
    feed[0].refresh_from_db()
    assert feed[0].revoked_at is not None
    assert send(client, feed[1], body(match)).status_code == 401


def test_dismissing_and_an_empty_post(host_client, client, tournament, feed, match):
    report_match(match, 1, 1)
    send(
        client,
        feed[1],
        body(match, final=True, state="finished", score={"home": 2, "away": 1}),
    )
    event = ControllerUpdate.objects.get(is_final=True)
    act(host_client, "dismiss", event)
    event.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.DISMISSED
    assert host_client.post(page(tournament), {}).status_code == 302


# --- The live state -----------------------------------------------------------------------


@pytest.fixture
def pushed(monkeypatch):
    calls = []
    monkeypatch.setattr(live_feed.live_push, "push", calls.append)
    return calls


def test_an_update_moves_the_live_state_and_pushes_it(client, feed, match, pushed):
    payload = body(
        match,
        swap=True,
        period="second_half",
        clock={"elapsed_s": 312.5, "remaining_s": 287.5},
        score={"home": 2, "away": 1},
    )
    assert send(client, feed[1], payload).json()["status"] == "applied"
    state = LiveState.objects.get(match=match)
    assert (state.source, state.key) == (LiveState.Source.CONTROLLER, f"gc:{feed[0].pk}")
    # The controller's home is the scoreboard's away team.
    assert (state.home, state.away, state.running, state.turned) == (1, 2, True, True)
    assert (state.game_stage, state.game_ms, state.remaining_ms) == (
        "second_half",
        312_500,
        287_500,
    )
    assert pushed == [match.pk]


@pytest.mark.sweep
def test_a_countdown_in_whole_seconds_stays_within_100_ms():
    """As SSL sends it: never the time played."""
    ms = dt.timedelta(milliseconds=1)
    state = LiveState(running=False, game_stage="pre", game_ms=0, remaining_ms=300_000)
    for beat in range(100):
        played = beat * 1370
        sent_at = BASE + played * ms
        now = sent_at + (beat % 4 * 100 + 20) * ms
        reading = {
            "game_stage": "first_half",
            "game_ms": 0,
            "remaining_ms": 300_000 - played // 1000 * 1000,
            "running": True,
        }
        set_clock(state, reading, at=sent_at, sent_at=sent_at, now=now)
        left = state.remaining_ms - (now - state.as_of) / ms
        assert abs(left - (300_000 - (now - BASE) / ms)) < 100
    # A correction of the time played alone counts too.
    corrected = reading | {"game_ms": 90_000}
    set_clock(state, corrected, at=sent_at, sent_at=sent_at, now=now)
    assert state.game_ms == 90_000


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("state", "period", "expected"),
    [
        ("pre", "first_half", "pre"),
        ("running", "first_half", "first_half"),
        ("half_time", "", "half_time"),
        ("running", "extra_time_1", "extra_time"),
        ("running", "penalty_shootout", "shootout"),
        ("finished", "penalty_shootout", "full_time"),
    ],
)
def test_the_controllers_state_and_period_give_the_stage(state, period, expected):
    parsed, _ = live_feed.parse(body(None, state=state, period=period))
    assert live_feed._stage_of(parsed) == expected


def test_a_phone_is_not_offered_to_go_on_from_a_controller(client, feed, match, pushed):
    send(client, feed[1], body(match, score={"home": 3, "away": 3}))
    details = client.get(
        reverse("soccer_api:match_detail"),
        HTTP_AUTHORIZATION=f"Bearer {mint_scorer_token(match)[1]}",
    )
    assert details.json()["live"] is None


def test_a_phone_row_is_not_overwritten_and_a_phone_takes_a_controller_row_over(
    client, feed, match, pushed
):
    send(client, feed[1], body(match, score={"home": 3, "away": 3}))
    assert LiveState.objects.get(match=match).source == LiveState.Source.CONTROLLER
    phone = SimulatedPhone(match.code)
    scorer = mint_scorer_token(match)[1]
    response = client.post(
        reverse("soccer_api:match_events"),
        data=json.dumps(phone.batch(phone.start(), phone.goal("home"))),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {scorer}",
    )
    assert response.status_code == 200, response.content
    state = LiveState.objects.get(match=match)
    assert (state.source, state.home, state.away) == (LiveState.Source.PHONE, 1, 0)
    pushes = len(pushed)
    assert (
        send(client, feed[1], body(match, 2, score={"home": 4, "away": 4})).json()["status"]
        == "applied"
    )
    state.refresh_from_db()
    assert (state.source, state.home, state.away) == (LiveState.Source.PHONE, 1, 0)
    assert len(pushed) == pushes  # a skipped controller update pushes nothing


def test_the_rate_limit_counts_each_session_of_a_token(client, feed, match, monkeypatch):
    split = django_ratelimit.core._split_rate
    monkeypatch.setattr(
        django_ratelimit.core, "_split_rate", lambda r: (2, 3600) if r == LIVE_RATE else split(r)
    )
    for seq in (1, 2):
        assert send(client, feed[1], body(match, seq)).status_code == 202
    limited = send(client, feed[1], body(match, 3))
    assert (limited.status_code, limited.json()) == (429, {"ok": False, "reason": "rate_limited"})
    assert limited["Retry-After"] == "60"
    assert send(client, feed[1], body(match, 4, session="b")).status_code == 202


@pytest.mark.sweep
def test_new_session_names_do_not_get_around_the_limits_of_a_token(
    client, feed, match, monkeypatch
):
    split = django_ratelimit.core._split_rate
    monkeypatch.setattr(
        django_ratelimit.core,
        "_split_rate",
        lambda r: (4, 3600) if r == LIVE_TOKEN_RATE else split(r),
    )
    monkeypatch.setattr(live_feed, "MAX_ROWS", 2)
    answers = [send(client, feed[1], body(match, session=name)).status_code for name in "abc"]
    assert answers == [202, 202, 403]
    # A session that is known goes on.
    assert send(client, feed[1], body(match, 2, session="a")).status_code == 202
    assert send(client, feed[1], body(match, session="d")).status_code == 429


def _phone_row(**over):
    now = timezone.now()
    values = {
        "source": LiveState.Source.PHONE,
        "key": "k" * 43,
        "run": uuid.uuid4(),
        "game_stage": LiveState.Stage.FIRST_HALF,
        "game_ms": 1000,
        "remaining_ms": 599_000,
        "running": True,
        "home": 1,
        "away": 0,
        "seq": 3,
        "as_of": now,
        "began_at": now,
        "last_seen": now,
        "sent_at": now,
    } | over
    return values


@pytest.mark.sweep
def test_a_phone_that_takes_the_row_while_a_controller_writes_keeps_it(
    client, feed, match, pushed, monkeypatch
):
    """Phones lock the tournament, controllers the match: the phone may write in between."""
    send(client, feed[1], body(match, score={"home": 3, "away": 3}))
    stage_of = live_feed._stage_of

    def phone_starts_a_run(b):
        LiveState.objects.filter(match=match).update(**_phone_row())
        return stage_of(b)

    monkeypatch.setattr(live_feed, "_stage_of", phone_starts_a_run)
    assert send(client, feed[1], body(match, 2)).json()["status"] == "applied"
    state = LiveState.objects.get(match=match)
    assert (state.source, state.seq, state.home) == (LiveState.Source.PHONE, 3, 1)
    assert pushed == [match.pk]


@pytest.mark.sweep
def test_a_phone_that_inserts_first_keeps_the_row_and_the_controller_gets_no_500(
    client, feed, match, pushed, monkeypatch
):
    stage_of = live_feed._stage_of

    def phone_inserts(b):
        LiveState.objects.create(match=match, **_phone_row())
        return stage_of(b)

    monkeypatch.setattr(live_feed, "_stage_of", phone_inserts)
    response = send(client, feed[1], body(match, score={"home": 3, "away": 3}))
    assert response.status_code == 202
    assert response.json()["status"] == "applied"
    assert LiveState.objects.get(match=match).source == LiveState.Source.PHONE
    assert pushed == []


@pytest.mark.sweep
def test_no_score_keeps_the_last_known_score(client, feed, match, pushed):
    send(client, feed[1], body(match, score={"home": 2, "away": 1}))
    send(client, feed[1], body(match, 2, score=None))
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away) == (2, 1)


# --- Loading a match ------------------------------------------------------------------------


def load(client, secret):
    url = "/api/v1/live/matches/?controller=test-gc"
    return client.get(url, HTTP_AUTHORIZATION=f"Bearer {secret}")


def test_a_controller_loads_the_open_matches_of_its_league_and_reports_by_id(
    client, tournament, host, match, pushed
):
    league, team = match.stage.league, match.home_team
    MatchFactory(stage=match.stage, away_team=None)
    report_match(MatchFactory(stage=match.stage), 1, 0)
    MatchFactory(stage=match.stage, visibility="internal")
    changed = MatchFactory(stage=match.stage)
    old, new = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    match.field = old
    match.save()
    set_visibility(tournament, [match.pk, changed.pk], "publish")
    # Not published yet: neither the new team nor the new field.
    changed.refresh_from_db()
    changed.away_team = TeamFactory(league=league)
    changed.save()
    match.refresh_from_db()
    match.field = new
    match.save()
    elsewhere = MatchFactory(stage__league__tournament=tournament)
    _, secret = mint(tournament, host, league=match.stage.league)
    assert load(client, "x.y").status_code == 401

    (loaded,) = load(client, secret).json()["matches"]
    assert (loaded["id"], loaded["code"], loaded["field"]) == (match.pk, match.code, old.name)
    assert loaded["home"] == {"id": team.pk, "name": team.name}
    assert loaded["away"]["name"] == match.away_team.name

    def report(match, token=secret):
        return send(client, token, body(match, score={"home": 1, "away": 0}))

    assert report(match).json()["subject"] == match.code
    # A token for one field loads what is published there, and may report it.
    tokens = [mint(tournament, host, field=field)[1] for field in (old, new)]
    assert [len(load(client, token).json()["matches"]) for token in tokens] == [1, 0]
    assert report(match, tokens[0]).json()["subject"] == match.code
    assert report(elsewhere).status_code == 403


# --- The events in the updates --------------------------------------------------------------


def test_the_differences_between_updates_are_the_matchs_events(
    client, tournament, feed, match, pushed
):
    def update(seq, home, away, period="first_half", session="a", **fields):
        score = {"home": home, "away": away}
        payload = body(match, seq, session=session, score=score, period=period, **fields)
        assert send(client, feed[1], payload).json()["status"] == "applied"

    update(1, 0, 0, state="pre")
    update(2, 0, 0)
    update(3, 1, 0)
    update(4, 1, 0)
    # An update got lost: this one makes up for it.
    update(6, 3, 1)
    update(7, 2, 1, state="paused")
    # The controller was restarted and goes on.
    update(8, 2, 1, state="paused", session="b")
    # The first one had not stopped, and counts on.
    update(9, 2, 2, state="paused")
    update(10, 2, 2, period="second_half", session="b")
    update(11, 2, 2, period="second_half", state="finished", session="b")
    # Reset for its next match before anyone confirmed the result.
    update(12, 0, 0, state="pre", session="b")

    events = list(match.live_events.order_by("pk"))
    assert [(e.type, e.data.get("side"), e.home, e.away) for e in events] == [
        ("stage_change", None, 0, 0),
        ("goal", "home", 1, 0),
        ("goal", "home", 3, 1),
        ("goal", "away", 3, 1),
        ("goal_removed", "home", 2, 1),
        ("clock_stop", None, 2, 1),
        ("goal", "away", 2, 2),
        ("stage_change", None, 2, 2),
        ("match_end", None, 2, 2),
    ]
    assert [e.seq for e in events] == [1, 2, 3, 4, 5, 6, 7, 1, 2]
    state = LiveState.objects.get(match=match)
    assert (state.seq, state.game_stage, state.home) == (2, "full_time", 2)
    assert possible_double_goals(tournament) == []
    home, away = f"Goal for {match.home_team}", f"Goal for {match.away_team}"
    # Restarts included, and none of it is a no-show.
    assert [moment.text for moment in timeline(match)] == [
        *("First half", home, home, away, f"{home} removed", away, "Second half", "Full time")
    ]
    logged = LogEntry.objects.get_for_objects(match.live_events.all())
    assert logged.count() == len(events)
    assert logged.filter(additional_data__category="gameplay").count() == 5
    assert {entry.additional_data["source"] for entry in logged} == {"live_feed"}


def test_a_controller_reset_after_the_result_does_not_count_the_goals_back(
    client, feed, match, pushed
):
    send(client, feed[1], body(match, 1, score={"home": 2, "away": 0}))
    report_match(match, 2, 0)
    before = match.live_events.count()
    send(client, feed[1], body(match, 2, state="pre", score={"home": 0, "away": 0}))
    assert match.live_events.count() == before
    assert LiveState.objects.get(match=match).home == 2


# --- What is kept -------------------------------------------------------------------------


def test_a_session_keeps_one_row_and_each_final_its_own(client, feed, match, pushed):
    for seq in range(1, 6):
        send(client, feed[1], body(match, seq, score={"home": seq, "away": 0}))
    send(client, feed[1], body(match, 6, final=True, state="finished"))
    send(client, feed[1], body(match, 7, state="finished"))
    rows = ControllerUpdate.objects.order_by("is_final")
    assert [(r.is_final, r.seq) for r in rows] == [(False, 7), (True, 6)]
    # The replaced rows still count: an older update of the session is stale.
    assert send(client, feed[1], body(match, 4)).json()["status"] == "stale"
    final = body(match, 6, final=True, state="finished")
    assert send(client, feed[1], final).json()["status"] == "duplicate"
    assert ControllerUpdate.objects.count() == 2
    # Going on with the same final state adds nothing, another score does.
    for seq, home in ((8, 5), (9, 5), (10, 5), (11, 6), (12, 6)):
        score = {"home": home, "away": 0}
        sent = body(match, seq, final=True, state="finished", score=score)
        assert send(client, feed[1], sent).json()["final"] == "staged"
    finals = ControllerUpdate.objects.filter(is_final=True)
    assert sorted(finals.values_list("seq", flat=True)) == [6, 8, 11]


@pytest.mark.sweep
def test_a_clock_that_runs_ahead_does_not_block_another_session(client, feed, match, pushed):
    ahead = (timezone.now() + dt.timedelta(days=1)).isoformat()
    send(client, feed[1], body(match, 1) | {"sent_at": ahead})
    right = body(match, 1, session="b") | {"sent_at": timezone.now().isoformat()}
    assert send(client, feed[1], right).json()["status"] == "applied"


def test_a_dismiss_from_an_old_page_leaves_a_confirmed_final(
    host_client, client, tournament, feed, match, host, pushed
):
    final = body(match, final=True, state="finished", score={"home": 1, "away": 0})
    send(client, feed[1], final)
    event = ControllerUpdate.objects.get(is_final=True)
    assert confirm_final(ControllerUpdate.objects.get(pk=event.pk), host=host)
    for action in ("dismiss", "confirm"):
        refused = act(host_client, action, event)
        assert refused.status_code == 409
        assert (host.get_full_name() or host.email) in refused.context["error"]
    event.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.CONFIRMED
