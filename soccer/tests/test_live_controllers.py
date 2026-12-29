"""Game controllers' live updates (contract v1):
the POST, finding the match, the live state, the soccer final, and the host's page."""

import datetime as dt
import json
import uuid
from pathlib import Path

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
    TeamFactory,
)
from soccer.api.auth import LIVE_RATE
from soccer.models import ControllerUpdate, LiveFeedToken, LiveState, Match, TeamAlias
from soccer.publish.matches import set_visibility
from soccer.services import live_feed, live_push
from soccer.services.live_events import possible_double_goals
from soccer.services.live_feed import MAX_BODY, confirm_final
from soccer.services.live_timeline import timeline
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.simulated_phone import SimulatedPhone
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).parent / "fixtures" / "live_feed"
URL = "/api/v1/live/events/"
BASE = dt.datetime(2026, 6, 18, 10, 15, tzinfo=dt.UTC)  # past: a later time is cut to now


def fixture(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line]


def mint(tournament, user, **limits):
    return LiveFeedToken.mint(
        tournament=tournament, created_by=user, label="GC", ttl=dt.timedelta(hours=4), **limits
    )


def body(seq=1, *, session="9f0c", kind="match", code="", field="", teams=(), **fields):
    return {
        "v": 1,
        "source": "test-gc",
        "event_id": f"test-gc-{session}-{seq}",
        "seq": seq,
        "sent_at": (BASE + dt.timedelta(seconds=seq)).isoformat(),
        "subject": {"kind": kind, "match_code": code, "field": field, "teams": list(teams)},
        "state": "running",
        "final": False,
        **fields,
    }


def sides(match, *, swap=False):
    home, away = (match.away_team, match.home_team) if swap else (match.home_team, match.away_team)
    return [{"side": "home", "name": home.name}, {"side": "away", "name": away.name}]


def send(client, secret, payload, **extra):
    data = payload if isinstance(payload, str | bytes) else json.dumps(payload)
    return client.post(
        URL,
        data=data,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {secret}",
        **extra,
    )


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
    response = send(client, feed[1], body(code=match.code, score={"home": 1, "away": 0}))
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
        response = send(client, secret, body(code=match.code))
        assert response.status_code == 401, secret
        assert response.json() == {"ok": False, "reason": "unauthorized"}
    assert not ControllerUpdate.objects.exists()


def test_a_token_stops_working_when_its_minter_is_no_longer_host(client, tournament, match):
    former = make_caller("host", tournament)
    _, secret = mint(tournament, former)
    assert send(client, secret, body(code=match.code)).status_code == 202
    TournamentMembership.objects.get(user=former, tournament=tournament).delete()
    assert send(client, secret, body(2, code=match.code)).status_code == 401


@pytest.mark.parametrize(
    ("limit", "names"), [("league", "match"), ("field", "match"), ("field", "field")]
)
def test_a_limited_token_cannot_post_for_another_league_or_field(
    client, tournament, host, match, limit, names
):
    own = {"league": LeagueFactory, "field": FieldFactory}[limit](tournament=tournament)
    _, secret = mint(tournament, host, **{limit: own})
    other = FieldFactory(tournament=tournament)
    subject = {"code": match.code} if names == "match" else {"field": other.name}
    response = send(client, secret, body(**subject))
    assert response.status_code == 403
    assert "subject" in response.json()["errors"]
    assert not ControllerUpdate.objects.exists()


def test_an_archived_tournament_refuses_updates(client, tournament, feed, match):
    tournament.is_archived = True
    tournament.save()
    assert send(client, feed[1], body(code=match.code)).status_code == 423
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
        ("__all__", {"source": "gc\x00"}),
        ("subject", {"subject": {"kind": "run", "code": "R1"}}),
        (
            "subject",
            {
                "subject": {
                    "kind": "match",
                    "teams": [{"side": "home", "name": "A"}, {"side": "home", "name": "B"}],
                }
            },
        ),
    ],
)
def test_a_malformed_body_is_refused_with_its_error(client, feed, key, change):
    response = send(client, feed[1], body() | change)
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert set(response.json()["errors"]) == {key}


@pytest.mark.sweep
@pytest.mark.parametrize("value", [{"y\x00": 1}, "\ud800", float("nan"), float("inf")])
def test_what_the_database_cannot_store_is_refused_anywhere_in_the_body(client, feed, value):
    assert send(client, feed[1], body() | {"detail": {"x": [value]}}).status_code == 400


@pytest.mark.sweep
def test_a_deeply_nested_body_is_refused(client, feed):
    nested = json.dumps(body())[:-1] + ', "detail": ' + "[" * 30_000 + "]" * 30_000 + "}"
    assert len(nested) < MAX_BODY  # past the size check, into the parser's recursion limit
    assert send(client, feed[1], nested).status_code == 400


def test_not_json_and_too_large_bodies_are_refused(client, feed):
    assert send(client, feed[1], "{not json").status_code == 400
    assert (
        send(client, feed[1], json.dumps(body() | {"detail": {"x": "y" * MAX_BODY}})).status_code
        == 400
    )
    assert not ControllerUpdate.objects.exists()


# --- Idempotency and order ----------------------------------------------------------------


def test_a_replay_is_a_duplicate_and_stores_nothing_new(client, feed, match):
    first = send(client, feed[1], body(code=match.code))
    again = send(client, feed[1], body(code=match.code))
    assert first.json()["status"] == "applied"
    assert again.status_code == 202
    assert again.json() == {"ok": True, "subject": match.code, "status": "duplicate"}
    assert ControllerUpdate.objects.count() == 1


def test_an_older_update_is_not_shown(client, feed, match):
    send(client, feed[1], body(5, code=match.code, score={"home": 2, "away": 0}))
    late = send(client, feed[1], body(3, code=match.code, score={"home": 1, "away": 0}))
    # Another device on the same match whose update was sent before the shown one.
    other = send(
        client, feed[1], body(4, session="b2", code=match.code, score={"home": 0, "away": 0})
    )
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


# --- Finding the match -------------------------------------------------------------


def test_field_and_teams_find_the_earliest_open_match_on_that_field(
    client, tournament, feed, stage
):
    pitch = FieldFactory(tournament=tournament, name="Field A", short_name="FA")
    home, away = TeamFactory(league=stage.league), TeamFactory(league=stage.league)
    report_match(MatchFactory(stage=stage, home_team=home, away_team=away, field=pitch), 1, 0)
    MatchFactory(stage=stage, home_team=home, away_team=away, field=pitch, scheduled_start=BASE)
    earlier = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        field=pitch,
        scheduled_start=BASE - dt.timedelta(hours=1),
    )
    MatchFactory(
        stage=stage, home_team=home, away_team=away, field=FieldFactory(tournament=tournament)
    )
    response = send(client, feed[1], body(field="FA", teams=sides(earlier)))
    assert response.json() == {"ok": True, "subject": earlier.code, "status": "applied"}
    assert ControllerUpdate.objects.get().match == earlier


def test_a_host_alias_maps_the_controllers_team_number(client, tournament, feed, match):
    TeamAlias.objects.create(league=match.stage.league, team=match.home_team, external_number=5)
    teams = [
        {"side": "home", "name": "BH", "number": 5},
        {"side": "away", "name": match.away_team.name},
    ]
    assert send(client, feed[1], body(teams=teams)).json()["subject"] == match.code


def test_unknown_teams_are_stored_unmatched(client, feed, match):
    teams = [{"side": "home", "name": "Nobody"}, {"side": "away", "name": match.away_team.name}]
    response = send(client, feed[1], body(teams=teams))
    assert response.json() == {"ok": True, "subject": None, "status": "stored_unmatched"}
    assert ControllerUpdate.objects.get().status == ControllerUpdate.Status.UNMATCHED


# --- The soccer final ---------------------------------------------------------------------


def staged_then_confirmed(match, host):
    """The waiting final leaves the match alone until the host confirms it."""
    event = ControllerUpdate.objects.get(match=match, is_final=True)
    assert event.final_state == ControllerUpdate.Final.STAGED
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert confirm_final(event, host=host)
    match.refresh_from_db()
    return match


def test_a_final_waits_for_the_host_and_then_saves_the_result(client, feed, match, host):
    response = send(
        client,
        feed[1],
        body(code=match.code, final=True, state="finished", score={"home": 2, "away": 1}),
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
    payload = body(
        teams=sides(match, swap=True), final=True, state="finished", score={"home": 3, "away": 0}
    )
    assert send(client, feed[1], payload).json()["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (0, 3)


def test_the_referees_result_wins_over_a_feed_final(client, feed, match, host):
    payload = body(code=match.code, final=True, state="finished", score={"home": 2, "away": 1})
    assert send(client, feed[1], payload).json()["final"] == "staged"
    report_match(match, 0, 0)  # the referee's submission, after the feed's final
    event = ControllerUpdate.objects.get(is_final=True)
    assert not confirm_final(event, host=host)
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (0, 0)
    event.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.STAGED
    assert "already has a result" in event.final_note


# --- Captured controller updates (the GC agents' mock receiver logs) ----------------------


@pytest.mark.sweep
def test_hsl_gamecontroller_updates(client, tournament, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="B-Human"),
        away_team=TeamFactory(league=stage.league, name="Ruhrbot Devils"),
    )
    lines = fixture("hsl.jsonl")
    statuses = []
    for line in lines:
        line["subject"]["match_code"] = match.code  # the code the operator typed
        statuses.append(send(client, feed[1], line).json())
    assert [s["status"] for s in statuses] == ["applied", "applied", "applied"]
    assert statuses[-1]["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (2, 1)


def test_ssl_game_controller_draw_after_a_shootout(client, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="TIGERs Mannheim"),
        away_team=TeamFactory(league=stage.league, name="ER-Force"),
    )
    clocks = []
    for line in fixture("ssl.jsonl"):
        line["subject"]["match_code"] = match.code
        result = send(client, feed[1], line).json()
        (state,) = live_push.states_of(stage.league.tournament)
        clocks.append((state["down"], state["left"]))
    # It never sends the time played, so the pages count down.
    assert clocks == [(True, 300_000), (True, 299_000), (True, 0)]
    assert list(live_push.playing_now(stage.league.tournament)) == [match.pk]
    assert result["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (1, 1)
    assert ControllerUpdate.objects.filter(match=match).latest("seq").period == "penalty_shootout"


@pytest.mark.sweep
def test_msl_refbox_final_found_by_field_and_teams(client, tournament, feed, stage, host):
    """No match code and no half length: the field and team names find the match."""
    arena = FieldFactory(tournament=tournament, name="MSL-1", short_name="M1")
    match = MatchFactory(
        stage=stage,
        field=arena,
        home_team=TeamFactory(league=stage.league, name="Tech United Eindhoven"),
        away_team=TeamFactory(league=stage.league, name="VDL Robotsports Falcons"),
    )
    running, final = (send(client, feed[1], line).json() for line in fixture("msl.jsonl"))
    assert running == {"ok": True, "subject": match.code, "status": "applied"}
    assert final["final"] == "staged"
    match = staged_then_confirmed(match, host)
    # The score leaves out the shoot-out, which travels in detail.shootout.
    assert (match.home_goals, match.away_goals) == (1, 1)
    assert ControllerUpdate.objects.get(is_final=True).clock_text == "16:02"
    state = LiveState.objects.get(match=match)
    assert (state.game_stage, state.game_ms, state.remaining_ms) == ("full_time", 962_000, None)


@pytest.mark.sweep
def test_rcssserver_updates_before_and_after_the_teams_connect(client, tournament, feed, stage):
    pitch = FieldFactory(tournament=tournament, name="SIM2D-1", short_name="S1")
    match = MatchFactory(
        stage=stage,
        field=pitch,
        home_team=TeamFactory(league=stage.league, name="Alpha"),
        away_team=TeamFactory(league=stage.league, name="Bravo"),
    )
    statuses = [send(client, feed[1], line).json()["status"] for line in fixture("sim2d.jsonl")]
    assert statuses == ["stored_unmatched", "applied", "applied"]
    shown = ControllerUpdate.objects.filter(
        match=match, status=ControllerUpdate.Status.APPLIED
    ).latest("seq")
    assert shown.clock == {"elapsed_s": 0.1, "remaining_s": 7.9}
    assert shown.clock_text == "0:07 left"


@pytest.mark.sweep
def test_rclm3_final_found_by_field_and_teams(client, tournament, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        field=FieldFactory(tournament=tournament, name="SIM3D-1", short_name="S3"),
        home_team=TeamFactory(league=stage.league, name="Magma Offenburg"),
        away_team=TeamFactory(league=stage.league, name="UT Austin Villa"),
    )
    (line,) = fixture("rclm3.jsonl")
    assert send(client, feed[1], line).json()["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (1, 2)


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
    assert send(client, feed[1], body(code=match.code)).status_code == 401


def test_adding_an_alias(host_client, tournament, match):
    host_client.post(
        page(tournament),
        {"action": "alias_add", "team": match.home_team.pk, "external_number": "7"},
    )
    alias = TeamAlias.objects.get()
    assert (alias.team, alias.external_number, alias.league) == (
        match.home_team,
        7,
        match.stage.league,
    )
    too_large = {"action": "alias_add", "team": match.away_team.pk, "external_number": 2**31}
    assert host_client.post(page(tournament), too_large).status_code == 302
    assert TeamAlias.objects.count() == 1


@pytest.mark.parametrize(("ticked", "goals"), [({}, (4, 2)), ({"swapped": "1"}, (2, 4))])
def test_assigning_an_unmatched_final_then_confirming_it(
    host_client, client, tournament, feed, match, host, ticked, goals
):
    payload = body(
        teams=[{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}],
        final=True,
        state="finished",
        score={"home": 4, "away": 2},
    )
    assert send(client, feed[1], payload).json()["status"] == "stored_unmatched"
    (listed,) = host_client.get(page(tournament)).context["unmatched"]  # the session's row
    act(host_client, "assign", listed, code=match.code, **ticked)
    event = ControllerUpdate.objects.get(is_final=True)
    assert (event.match, event.status, event.final_state) == (
        match,
        ControllerUpdate.Status.APPLIED,
        ControllerUpdate.Final.STAGED,
    )
    # The sides hold for what the session sends later.
    send(client, feed[1], payload | {"event_id": "test-gc-9f0c-2", "seq": 2, "final": False})
    live = LiveState.objects.get(match=match)
    assert (live.home, live.away) == goals
    host_client.post(page(tournament), {"action": "confirm", "item": event.pk})
    event.refresh_from_db()
    match.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.CONFIRMED and event.handled_by == host
    assert match.status == Match.Status.COMPLETED
    assert (match.home_goals, match.away_goals) == goals


def test_dismissing_and_an_empty_post(host_client, client, tournament, feed, match):
    report_match(match, 1, 1)
    send(
        client,
        feed[1],
        body(code=match.code, final=True, state="finished", score={"home": 2, "away": 1}),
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
        code=match.code,
        teams=sides(match, swap=True),
        period="second_half",
        clock={"elapsed_s": 312.5, "remaining_s": 287.5},
        score={"home": 2, "away": 1},
    )
    assert send(client, feed[1], payload).json()["status"] == "applied"
    state = LiveState.objects.get(match=match)
    assert (state.source, state.key) == (LiveState.Source.CONTROLLER, f"gc:{feed[0].pk}")
    # The controller's home is the scoreboard's away team.
    assert (state.home, state.away, state.running) == (1, 2, True)
    assert (state.game_stage, state.game_ms, state.remaining_ms) == (
        "second_half",
        312_500,
        287_500,
    )
    assert pushed == [match.pk]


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
def test_the_controllers_state_and_period_give_the_stage(
    client, feed, match, pushed, state, period, expected
):
    send(client, feed[1], body(code=match.code, state=state, period=period))
    assert LiveState.objects.get(match=match).game_stage == expected


def test_a_phone_is_not_offered_to_go_on_from_a_controller(client, feed, match, pushed):
    send(client, feed[1], body(code=match.code, score={"home": 3, "away": 3}))
    details = client.get(
        reverse("soccer_api:match_detail"),
        HTTP_AUTHORIZATION=f"Bearer {mint_scorer_token(match)[1]}",
    )
    assert details.json()["live"] is None


def test_a_phone_row_is_not_overwritten_and_a_phone_takes_a_controller_row_over(
    client, feed, match, pushed
):
    send(client, feed[1], body(code=match.code, score={"home": 3, "away": 3}))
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
        send(client, feed[1], body(2, code=match.code, score={"home": 4, "away": 4})).json()[
            "status"
        ]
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
        assert send(client, feed[1], body(seq, code=match.code)).status_code == 202
    limited = send(client, feed[1], body(3, code=match.code))
    assert (limited.status_code, limited.json()) == (429, {"ok": False, "reason": "rate_limited"})
    assert limited["Retry-After"] == "60"
    assert send(client, feed[1], body(4, session="b", code=match.code)).status_code == 202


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
        "last_seen": now,
        "sent_at": now,
    } | over
    return values


@pytest.mark.sweep
def test_a_phone_that_takes_the_row_while_a_controller_writes_keeps_it(
    client, feed, match, pushed, monkeypatch
):
    """Phones lock the tournament, controllers the match: the phone may write in between."""
    send(client, feed[1], body(code=match.code, score={"home": 3, "away": 3}))
    stage_of = live_feed._stage_of

    def phone_starts_a_run(b):
        LiveState.objects.filter(match=match).update(**_phone_row())
        return stage_of(b)

    monkeypatch.setattr(live_feed, "_stage_of", phone_starts_a_run)
    assert send(client, feed[1], body(2, code=match.code)).json()["status"] == "applied"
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
    response = send(client, feed[1], body(code=match.code, score={"home": 3, "away": 3}))
    assert response.status_code == 202
    assert response.json()["status"] == "applied"
    assert LiveState.objects.get(match=match).source == LiveState.Source.PHONE
    assert pushed == []


@pytest.mark.sweep
def test_no_score_keeps_the_last_known_score(client, feed, match, pushed):
    send(client, feed[1], body(code=match.code, score={"home": 2, "away": 1}))
    send(client, feed[1], body(2, code=match.code, score=None))
    state = LiveState.objects.get(match=match)
    assert (state.home, state.away) == (2, 1)


# --- Loading a match ------------------------------------------------------------------------


def load(client, secret):
    return client.get("/api/v1/live/matches/", HTTP_AUTHORIZATION=f"Bearer {secret}")


def test_a_controller_loads_the_open_matches_of_its_league_and_reports_by_id(
    client, tournament, host, match, pushed
):
    league, team = match.stage.league, match.home_team
    TeamAlias.objects.create(league=league, team=team, external_number=5)
    TeamAlias.objects.create(league=league, team=team, external_name="BH")
    MatchFactory(stage=match.stage, away_team=None)
    report_match(MatchFactory(stage=match.stage), 1, 0)
    MatchFactory(stage=match.stage, visibility="internal")
    changed = MatchFactory(stage=match.stage)
    set_visibility(tournament, [match.pk, changed.pk], "publish")
    # Not published yet: neither the new team nor the new field.
    changed.refresh_from_db()
    changed.away_team = TeamFactory(league=league)
    changed.save()
    match.refresh_from_db()
    match.field = FieldFactory(tournament=tournament)
    match.save()
    elsewhere = MatchFactory(stage__league__tournament=tournament)
    _, secret = mint(tournament, host, league=match.stage.league)
    assert load(client, "x.y").status_code == 401

    (loaded,) = load(client, secret).json()["matches"]
    assert (loaded["id"], loaded["code"], loaded["field"]) == (match.pk, match.code, None)
    assert loaded["home"] == {
        "id": team.pk,
        "name": team.name,
        "number": 5,
        "controller_name": "BH",
    }
    assert loaded["away"]["name"] == match.away_team.name

    def report(seq, match_id, teams=()):
        payload = body(seq, teams=teams, score={"home": 1, "away": 0})
        payload["subject"]["match_id"] = match_id
        return send(client, secret, payload)

    assert report(1, match.pk).json()["subject"] == match.code
    assert report(2, elsewhere.pk).status_code == 403
    # A loaded match that is gone is not replaced by a guess.
    assert report(3, 10**9, sides(match)).json()["status"] == "stored_unmatched"


# --- The events in the updates --------------------------------------------------------------


def test_the_differences_between_updates_are_the_matchs_events(
    client, tournament, feed, match, pushed
):
    def update(seq, home, away, period="first_half", session="a", **fields):
        score = {"home": home, "away": away}
        payload = body(seq, session=session, code=match.code, score=score, period=period, **fields)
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
    assert logged.count() == 5
    assert {entry.additional_data["source"] for entry in logged} == {"live_feed"}


def test_a_controller_reset_after_the_result_does_not_count_the_goals_back(
    client, feed, match, pushed
):
    send(client, feed[1], body(1, code=match.code, score={"home": 2, "away": 0}))
    report_match(match, 2, 0)
    before = match.live_events.count()
    send(client, feed[1], body(2, code=match.code, state="pre", score={"home": 0, "away": 0}))
    assert match.live_events.count() == before
    assert LiveState.objects.get(match=match).home == 2


# --- What is kept -------------------------------------------------------------------------


def test_a_session_keeps_one_row_and_each_final_its_own(client, feed, match, pushed):
    for seq in range(1, 6):
        send(client, feed[1], body(seq, code=match.code, score={"home": seq, "away": 0}))
    send(client, feed[1], body(6, code=match.code, final=True, state="finished"))
    send(client, feed[1], body(7, code=match.code, state="finished"))
    rows = ControllerUpdate.objects.order_by("is_final")
    assert [(r.is_final, r.seq) for r in rows] == [(False, 7), (True, 6)]
    # The replaced rows still count: an older update of the session is stale.
    assert send(client, feed[1], body(4, code=match.code)).json()["status"] == "stale"
    final = body(6, code=match.code, final=True, state="finished")
    assert send(client, feed[1], final).json()["status"] == "duplicate"
    assert ControllerUpdate.objects.count() == 2


def test_an_assigned_session_sends_its_later_updates_to_the_match(
    host_client, client, tournament, feed, match, pushed
):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    send(client, feed[1], body(1, teams=ghosts))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    # A newer update about the same match does not refuse the click.
    send(client, feed[1], body(2, teams=ghosts))
    act(host_client, "assign", listed, code=match.code)
    later = send(client, feed[1], body(3, teams=ghosts, score={"home": 1, "away": 0}))
    assert later.json() == {"ok": True, "subject": match.code, "status": "applied"}
    assert LiveState.objects.get(match=match).home == 1
    assert host_client.get(page(tournament)).context["unmatched"] == []


def test_a_dismissed_session_stays_dismissed(host_client, client, tournament, feed):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    send(client, feed[1], body(1, teams=ghosts))
    other = send(client, feed[1], body(1, session="zz", teams=ghosts))
    assert other.json()["status"] == "stored_unmatched"
    listed = host_client.get(page(tournament)).context["unmatched"]
    assert len(listed) == 2
    mine = next(r for r in listed if r.session == "test-gc-9f0c")
    act(host_client, "dismiss", mine)
    send(client, feed[1], body(2, teams=ghosts))
    send(client, feed[1], body(3, teams=ghosts, final=True, state="finished"))
    listed = host_client.get(page(tournament)).context["unmatched"]
    assert [r.session for r in listed] == ["test-gc-zz"]
    assert (
        ControllerUpdate.objects.get(is_final=True).final_state == ControllerUpdate.Final.DISMISSED
    )


def _next_match(match):
    return MatchFactory(stage=match.stage)


def test_an_assignment_ends_when_the_session_moves_to_another_match(
    host_client, client, tournament, feed, match, pushed
):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    send(client, feed[1], body(1, teams=ghosts))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    act(host_client, "assign", listed, code=match.code)
    after = _next_match(match)
    later = send(client, feed[1], body(2, teams=sides(after), score={"home": 1, "away": 0}))
    assert later.json()["subject"] == after.code
    assert LiveState.objects.get(match=after).home == 1


def test_a_session_stays_on_its_match_after_the_result(client, feed, match, pushed):
    """Without a match code, the teams' next meeting must not get this one's updates."""
    payload = {"teams": sides(match), "score": {"home": 1, "away": 0}}
    assert send(client, feed[1], body(1, **payload)).json()["subject"] == match.code
    MatchFactory(stage=match.stage, home_team=match.home_team, away_team=match.away_team)
    report_match(match, 1, 0)
    assert send(client, feed[1], body(2, **payload)).json()["subject"] == match.code
    assert LiveState.objects.count() == 1


def test_an_unmatched_final_waits_on_its_own_when_the_session_moves_on(
    host_client, client, tournament, feed, match, pushed
):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    others = [{"side": "away", "name": "Q"}, {"side": "home", "name": "P"}]
    send(client, feed[1], body(1, teams=ghosts))
    (before,) = host_client.get(page(tournament)).context["unmatched"]
    send(client, feed[1], body(2, teams=ghosts, final=True, state="finished"))
    send(client, feed[1], body(3, teams=others))
    # The page is from before the controller moved on.
    refused = act(host_client, "assign", before, code=match.code)
    assert (refused.status_code, match.code in refused.content.decode()) == (409, True)
    session, final = host_client.get(page(tournament)).context["unmatched"]
    assert (session.teams_text, final.teams_text) == ("P vs Q", "X vs Y")
    act(host_client, "assign", session, code=match.code)
    assert host_client.get(page(tournament)).context["unmatched"] == [final]
    after = _next_match(match)
    act(host_client, "assign", final, code=after.code)
    final.refresh_from_db()
    session.refresh_from_db()
    assert (session.match, final.match) == (match, after)


@pytest.mark.sweep
def test_an_update_on_its_way_does_not_undo_an_assignment(
    host_client, client, tournament, feed, match, pushed, monkeypatch
):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    send(client, feed[1], body(1, teams=ghosts))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    resolve = live_feed.resolve

    def a_host_assigns_meanwhile(token, b):
        act(host_client, "assign", listed, code=match.code)
        return resolve(token, b)

    monkeypatch.setattr(live_feed, "resolve", a_host_assigns_meanwhile)
    later = send(client, feed[1], body(2, teams=ghosts))
    assert later.json() == {"ok": True, "subject": match.code, "status": "applied"}


def test_a_session_is_not_assigned_outside_its_tokens_league(
    host_client, client, tournament, host, match, pushed
):
    other = LeagueFactory(tournament=tournament)
    _, secret = mint(tournament, host, league=other)
    send(client, secret, body(teams=[{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    act(host_client, "assign", listed, code=match.code)
    assert host_client.get(page(tournament)).context["unmatched"] == [listed]


@pytest.mark.sweep
def test_a_token_does_not_reach_another_tokens_session(
    client, tournament, host, feed, match, pushed
):
    other = LeagueFactory(tournament=tournament)
    _, limited = mint(tournament, host, league=other)
    send(client, feed[1], body(1, code=match.code))
    send(client, limited, body(9, teams=[{"side": "home", "name": "X"}]))
    assert send(client, feed[1], body(2, code=match.code)).json()["status"] == "applied"


@pytest.mark.sweep
def test_a_clock_that_runs_ahead_does_not_block_another_session(client, feed, match, pushed):
    ahead = (timezone.now() + dt.timedelta(days=1)).isoformat()
    send(client, feed[1], body(1, code=match.code) | {"sent_at": ahead})
    right = body(1, session="b", code=match.code) | {"sent_at": timezone.now().isoformat()}
    assert send(client, feed[1], right).json()["status"] == "applied"


def test_a_dismiss_from_an_old_page_leaves_a_confirmed_final(
    host_client, client, tournament, feed, match, host, pushed
):
    final = body(code=match.code, final=True, state="finished", score={"home": 1, "away": 0})
    send(client, feed[1], final)
    event = ControllerUpdate.objects.get(is_final=True)
    assert confirm_final(ControllerUpdate.objects.get(pk=event.pk), host=host)
    for action in ("dismiss", "confirm"):
        refused = act(host_client, action, event)
        assert refused.status_code == 409
        assert (host.get_full_name() or host.email) in refused.context["error"]
    event.refresh_from_db()
    assert event.final_state == ControllerUpdate.Final.CONFIRMED


def test_a_dismissal_ends_when_the_session_moves_to_another_match(
    host_client, client, tournament, feed, match, pushed
):
    ghosts = [{"side": "home", "name": "X"}, {"side": "away", "name": "Y"}]
    send(client, feed[1], body(1, teams=ghosts))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    act(host_client, "dismiss", listed)
    others = [{"side": "home", "name": "P"}, {"side": "away", "name": "Q"}]
    send(client, feed[1], body(2, teams=others, final=True, state="finished"))
    (listed,) = host_client.get(page(tournament)).context["unmatched"]
    assert listed.seq == 2
    assert ControllerUpdate.objects.get(is_final=True).final_state == ControllerUpdate.Final.STAGED
