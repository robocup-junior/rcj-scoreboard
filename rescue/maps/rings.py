"""Cognitive targets: five rings, each one colour, and the victim state their sum gives.

The rule is data of the element type's ``rings`` attribute (``rule_data``)::

    {"colours": {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2},   # ring colour -> value
     "states": {"harmed": 2, "stable": 1, "unharmed": 0},     # state -> the sum that gives it
     "other": "fake",                                         # any other sum
     "count": 5}                                              # rings per target (default 5)

:func:`rings_state` reads a pattern. The browser has the same function
(``static/js/rescue_cognitive_rings.js``); ``tests/browser/test_rescue_editor_parity.py`` checks it on
every pattern of the standard rule.

The idea and the colour values come from the cognitive-target generator of the Rescue CMS
(https://github.com/robocup-junior/rcj-rescue-cms, MIT, Copyright (c) 2016 Fredrik Lofgren).
"""

from __future__ import annotations

DEFAULT_COUNT = 5


def rings_state(rings, rule_data: dict) -> str | None:
    """The state a pattern gives: the state whose sum it makes, else the rule's ``other``. None when
    ``rings`` is not a full pattern of the rule's colours."""
    colours = rule_data["colours"]
    count = int(rule_data.get("count", DEFAULT_COUNT))
    if not isinstance(rings, (list, tuple)) or len(rings) != count:
        return None
    if any(not isinstance(r, str) or r not in colours for r in rings):
        return None
    total = sum(colours[r] for r in rings)
    return next(
        (state for state, value in rule_data["states"].items() if value == total),
        rule_data.get("other", ""),
    )
