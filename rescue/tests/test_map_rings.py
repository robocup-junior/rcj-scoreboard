"""Cognitive targets: the state five rings give, and the generator's draw (``rescue/maps/rings.py``).
The browser parity test checks the twin on all 3,125 patterns."""

import itertools
import random
from collections import Counter

import pytest

from rescue.elements.seeds import COGNITIVE_RINGS as RULE
from rescue.maps.rings import ring_pattern, rings_state

STATES = ["harmed", "stable", "unharmed", "fake"]
PATTERNS = [
    ("".join(p), rings_state(list(p), RULE))
    for p in itertools.product(RULE["colours"], repeat=RULE["count"])
]


@pytest.mark.sweep
def test_every_pattern_gives_the_state_its_sum_does_and_the_states_are_counted_as_the_rule_says():
    patterns = PATTERNS
    assert len(patterns) == 5**5
    # five rings worth -2 to 2: the sums 2, 1 and 0 are the states, every other sum is fake
    assert Counter(s for _, s in patterns) == {
        "harmed": 320,
        "stable": 365,
        "unharmed": 381,
        "fake": 5**5 - 320 - 365 - 381,
    }


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_the_draw_is_uniform_among_the_patterns_of_a_state_and_avoids_the_one_before():
    patterns = [p for p, s in PATTERNS if s == "harmed"]
    rng = random.Random(1)
    drawn = Counter("".join(ring_pattern("harmed", rng, RULE)) for _ in range(len(patterns) * 40))
    assert set(drawn) == set(patterns)  # every pattern comes up
    assert max(drawn.values()) < 40 * 2 and min(drawn.values()) > 40 / 3  # none favoured
    previous = ring_pattern("harmed", rng, RULE)
    again = [ring_pattern("harmed", rng, RULE, previous=previous) for _ in range(300)]
    assert again.count(previous) < 300 * 0.01 + 3  # redrawn once: a repeat needs two equal draws


def test_a_state_no_pattern_gives_has_no_draw():
    assert ring_pattern("dead", random.Random(0), RULE) is None
