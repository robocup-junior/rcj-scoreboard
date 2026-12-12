"""Cognitive targets: the state five rings give, and the generator's draw (``rescue/maps/rings.py``).
The fixture of all 3,125 patterns is what the browser twin is tested against."""

import json
import random
from collections import Counter
from pathlib import Path

import pytest

from rescue.maps.rings import ring_pattern, rings_state
from rescue.rules.layout.element_types import COGNITIVE_RINGS as RULE

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "rings.json").read_text("utf-8"))
STATES = ["harmed", "stable", "unharmed", "fake"]


def test_the_fixture_holds_every_pattern_once_with_the_state_the_rule_gives():
    patterns = FIXTURE["patterns"]
    assert FIXTURE["rule"] == RULE
    assert len(patterns) == 5**5 == len({p for p, _ in patterns})
    assert all(rings_state(list(p), RULE) == state for p, state in patterns)
    # five rings worth -2 to 2: the sums 2, 1 and 0 are the states, every other sum is fake
    assert Counter(s for _, s in patterns) == {
        "harmed": 320,
        "stable": 365,
        "unharmed": 381,
        "fake": 5**5 - 320 - 365 - 381,
    }


@pytest.mark.parametrize(
    ("rings", "state"),
    [
        ("YYYBR", "stable"),  # 0 + 0 + 0 + 2 - 1
        ("BBYYY", "fake"),  # 4
        ("YYYYY", "unharmed"),
        ("BYYYY", "harmed"),
        ("KKKKK", "fake"),  # -10
        ("GGYYY", "harmed"),
    ],
)
def test_the_sum_of_the_rings_is_the_state(rings, state):
    assert rings_state(list(rings), RULE) == state


@pytest.mark.parametrize(
    "rings", [None, "YYYYY", ["Y"] * 4, ["Y"] * 6, ["Y"] * 4 + ["purple"], [1] * 5]
)
def test_a_pattern_that_is_not_five_known_colours_has_no_state(rings):
    assert rings_state(rings, RULE) is None


@pytest.mark.parametrize("state", STATES)
def test_a_drawn_pattern_gives_the_wanted_state_and_fake_is_in_none(state):
    rng = random.Random(7)
    for _ in range(200):
        assert rings_state(ring_pattern(state, rng, RULE), RULE) == state


def test_the_draw_is_uniform_among_the_patterns_of_a_state_and_avoids_the_one_before():
    patterns = [p for p, s in FIXTURE["patterns"] if s == "harmed"]
    rng = random.Random(1)
    drawn = Counter("".join(ring_pattern("harmed", rng, RULE)) for _ in range(len(patterns) * 40))
    assert set(drawn) == set(patterns)  # every pattern comes up
    assert max(drawn.values()) < 40 * 2 and min(drawn.values()) > 40 / 3  # none favoured
    previous = ring_pattern("harmed", rng, RULE)
    again = [ring_pattern("harmed", rng, RULE, previous=previous) for _ in range(300)]
    assert again.count(previous) < 300 * 0.01 + 3  # redrawn once: a repeat needs two equal draws


def test_a_state_no_pattern_gives_has_no_draw():
    assert ring_pattern("dead", random.Random(0), RULE) is None
