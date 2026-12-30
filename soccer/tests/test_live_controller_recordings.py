"""The updates that real controllers sent to a stand-in for the live feed API, recorded there."""

import pytest
from django.core.cache import cache

from core.tests.factories import TeamFactory
from soccer.models import ControllerUpdate, LiveState
from soccer.services import live_push
from soccer.services.live_timeline import timeline
from soccer.tests.factories import MatchFactory
from soccer.tests.live_controller import fixture, mint, send, staged_then_confirmed

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def feed(tournament, host):
    return mint(tournament, host)


@pytest.mark.sweep
def test_hsl_gamecontroller_updates(client, tournament, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="B-Human"),
        away_team=TeamFactory(league=stage.league, name="Ruhrbot Devils"),
    )
    lines = fixture("hsl.jsonl", match)
    statuses = []
    for line in lines:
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
    for line in fixture("ssl.jsonl", match):
        result = send(client, feed[1], line).json()
        (state,) = live_push.states_of(stage.league.tournament)
        clocks.append((state["down"], state["left"]))
    # It never sends the time played, so the pages count down.
    assert clocks == [(True, 300_000), (True, 299_000), (True, 0)]
    assert {moment.clock[-4:] for moment in timeline(match)} == {"left"}
    assert list(live_push.playing_now(stage.league.tournament)) == [match.pk]
    assert result["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (1, 1)
    assert ControllerUpdate.objects.filter(match=match).latest("seq").period == "penalty_shootout"


@pytest.mark.sweep
def test_msl_refbox_final_without_a_half_length(client, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Tech United Eindhoven"),
        away_team=TeamFactory(league=stage.league, name="VDL Robotsports Falcons"),
    )
    running, final = (send(client, feed[1], line).json() for line in fixture("msl.jsonl", match))
    assert running == {"ok": True, "subject": match.code, "status": "applied"}
    assert final["final"] == "staged"
    match = staged_then_confirmed(match, host)
    # The score leaves out the shoot-out, which travels in detail.shootout.
    assert (match.home_goals, match.away_goals) == (1, 1)
    assert ControllerUpdate.objects.get(is_final=True).clock_text == "16:02"
    state = LiveState.objects.get(match=match)
    assert (state.game_stage, state.game_ms, state.remaining_ms) == ("full_time", 962_000, None)


@pytest.mark.sweep
def test_rcssserver_updates_before_and_after_the_teams_connect(client, feed, stage):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Alpha"),
        away_team=TeamFactory(league=stage.league, name="Bravo"),
    )
    statuses = [
        send(client, feed[1], line).json()["status"] for line in fixture("sim2d.jsonl", match)
    ]
    assert statuses == ["applied", "applied", "applied"]
    shown = ControllerUpdate.objects.filter(
        match=match, status=ControllerUpdate.Status.APPLIED
    ).latest("seq")
    assert shown.clock == {"elapsed_s": 0.1, "remaining_s": 7.9}
    assert shown.clock_text == "0:07 left"


@pytest.mark.sweep
def test_rclm3_final(client, feed, stage, host):
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Magma Offenburg"),
        away_team=TeamFactory(league=stage.league, name="UT Austin Villa"),
    )
    (line,) = fixture("rclm3.jsonl", match)
    assert send(client, feed[1], line).json()["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == (1, 2)
