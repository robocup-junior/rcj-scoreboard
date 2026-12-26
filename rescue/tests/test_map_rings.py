"""Cognitive targets: the state five rings give, and the generator's draw (``rescue/maps/rings.py``).
The browser parity test checks the twin on all 3,125 patterns."""

import itertools
import random

import pytest

from rescue.elements.seeds import COGNITIVE_RINGS as RULE
from rescue.maps.rings import ring_pattern, rings_state

STATES = ["harmed", "stable", "unharmed", "fake"]
PATTERNS = [
    ("".join(p), rings_state(list(p), RULE))
    for p in itertools.product(RULE["colours"], repeat=RULE["count"])
]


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


def test_a_state_no_pattern_gives_has_no_draw():
    assert ring_pattern("dead", random.Random(0), RULE) is None
