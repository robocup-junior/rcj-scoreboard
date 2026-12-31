"""The updates of one whole match that each game controller really sent to this server, without the
ones that repeat a state."""

import pytest
from django.core.cache import cache

from soccer.models import ControllerUpdate
from soccer.services import live_push
from soccer.services.live_timeline import timeline
from soccer.tests.factories import MatchFactory
from soccer.tests.live_controller import body, fixture, mint, send, staged_then_confirmed

pytestmark = pytest.mark.django_db
HALVES = ["pre", "first_half", "half_time", "second_half", "full_time"]


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _shown(match):
    (state,) = live_push.states_of(match.stage.league.tournament)
    return state


def _without_repeats(values):
    return [v for i, v in enumerate(values) if i == 0 or v != values[i - 1]]


@pytest.mark.parametrize(
    ("name", "scores"),
    [
        ("hsl", [(0, 0), (1, 0), (2, 0)]),
        pytest.param("ssl", [(0, 0), (1, 0), (1, 1)], marks=pytest.mark.sweep),
        pytest.param("msl", [(0, 0), (1, 0)], marks=pytest.mark.sweep),
        pytest.param("sim2d", [(0, 0), (1, 0)], marks=pytest.mark.sweep),
        pytest.param("rclm3", [(0, 0), (1, 0)], marks=pytest.mark.sweep),
    ],
)
def test_a_whole_match(client, tournament, match, host, name, scores):
    """Pages follow it from before the start to the end, and its final waits for a host."""
    _, secret = mint(tournament, host)
    answers, shown = [], []
    for line in fixture(f"{name}.jsonl", match):
        answers.append(send(client, secret, line).json())
        shown.append(_shown(match))
        assert shown[-1]["running"] == (line["state"] == "running")
    assert {answer["status"] for answer in answers} == {"applied"}
    assert _without_repeats([(s["home"], s["away"]) for s in shown]) == scores
    assert _without_repeats([s["stage"] for s in shown]) == HALVES
    assert answers[-1]["final"] == "staged"
    match = staged_then_confirmed(match, host)
    assert (match.home_goals, match.away_goals) == scores[-1]


def test_a_draw_after_a_shootout_from_a_controller_that_sends_only_the_time_left(
    client, tournament, match, host
):
    _, secret = mint(tournament, host)
    start = {"period": "first_half", "score": {"home": 0, "away": 0}}
    end = {
        "state": "finished",
        "period": "penalty_shootout",
        "score": {"home": 1, "away": 1},
        "final": True,
        "detail": {"shootout": {"home": 3, "away": 2}},
    }
    clocks = []
    for seq, (left, fields) in enumerate([(300, start), (0, end)], 1):
        update = body(match, seq, clock={"remaining_s": left}, **fields)
        answer = send(client, secret, update).json()
        clocks.append((_shown(match)["down"], _shown(match)["left"]))
    assert clocks == [(True, 300_000), (True, 0)]
    assert {moment.clock[-4:] for moment in timeline(match)} == {"left"}
    assert list(live_push.playing_now(tournament)) == [match.pk]
    assert answer["final"] == "staged"
    match = staged_then_confirmed(match, host)
    # The score leaves out the shoot-out, which stays in the detail.
    assert (match.home_goals, match.away_goals) == (1, 1)
    final = ControllerUpdate.objects.get(is_final=True)
    assert final.payload["detail"]["shootout"] == {"home": 3, "away": 2}
