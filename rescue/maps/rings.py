"""Cognitive targets: five rings, each one colour, and the victim state their sum gives.

The rule is data of the element type's ``rings`` attribute (``rule_data``)::

    {"colours": {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2},   # ring colour -> value
     "states": {"harmed": 2, "stable": 1, "unharmed": 0},     # state -> the sum that gives it
     "other": "fake",                                         # any other sum
     "count": 5}                                              # rings per target (default 5)

``rings_state`` reads a pattern, ``ring_pattern`` draws one for a wanted state. The browser has the
same two functions (``static/js/rescue_cognitive_rings.js``); ``rescue/tests/fixtures/rings.json``
holds every pattern of the standard rule with its state, and both languages are tested on it.

The idea (and the colour values) come from the cognitive-target generator of the Rescue CMS
(https://github.com/robocup-junior/rcj-rescue-cms, MIT, Copyright (c) 2016 Fredrik Lofgren),
rewritten as pure functions.
"""

from __future__ import annotations

import itertools
import json
from functools import lru_cache

DEFAULT_COUNT = 5


def _rule(rule_data: dict) -> tuple[dict, dict, str, int]:
    return (
        rule_data["colours"],
        rule_data["states"],
        rule_data.get("other", ""),
        int(rule_data.get("count", DEFAULT_COUNT)),
    )


def rings_total(rings, rule_data: dict) -> int | None:
    """The sum of the ring values, or None when ``rings`` is not a full pattern of known colours."""
    colours, _states, _other, count = _rule(rule_data)
    if not isinstance(rings, (list, tuple)) or len(rings) != count:
        return None
    if any(not isinstance(r, str) or r not in colours for r in rings):
        return None
    return sum(colours[r] for r in rings)


def rings_state(rings, rule_data: dict) -> str | None:
    """The state a pattern gives: the state whose sum it makes, else the rule's ``other``. None when
    ``rings`` is not a full pattern of the rule's colours."""
    total = rings_total(rings, rule_data)
    if total is None:
        return None
    _colours, states, other, _count = _rule(rule_data)
    return next((state for state, value in states.items() if value == total), other)


@lru_cache(maxsize=8)
def _patterns_by_state(key: str) -> dict[str, tuple[tuple[str, ...], ...]]:
    rule_data = json.loads(key)
    colours = rule_data["colours"]
    count = int(rule_data.get("count", DEFAULT_COUNT))
    out: dict[str, list[tuple[str, ...]]] = {}
    for pattern in itertools.product(colours, repeat=count):
        out.setdefault(rings_state(pattern, rule_data), []).append(pattern)
    return {state: tuple(found) for state, found in out.items()}


def ring_pattern(state: str, rng, rule_data: dict, *, previous=None) -> list[str] | None:
    """A pattern of ``state`` drawn uniformly among all patterns that give it (``rng`` has
    ``choice``). ``previous``: a pattern to avoid, redrawn once when it comes up again. None when no
    pattern gives ``state``."""
    found = _patterns_by_state(json.dumps(rule_data, sort_keys=True)).get(state)
    if not found:
        return None
    pattern = list(rng.choice(found))
    if previous is not None and pattern == list(previous) and len(found) > 1:
        pattern = list(rng.choice(found))
    return pattern
