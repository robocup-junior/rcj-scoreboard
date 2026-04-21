"""Placeholder resolution service — spec §10.5, issue #24.

Propagates a terminal feeder match's winner / loser into scheduled
dependent matches in the same tournament whose ``home_placeholder``
/ ``away_placeholder`` references the feeder's code. Called inside
the caller's transaction (result-submission #35, reopen endpoint
#29). Not a post_save signal.

See docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match builder). v1 has no non-SE
# extension planned; promote to a shared helper if a third consumer
# or non-SE variant lands.
_WINNER_PREFIX = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


def resolve_downstream_placeholders(match, *, actor=None):
    """Propagate ``match``'s state to every scheduled dependent in
    the same tournament whose placeholder references ``match.code``.

    See the design doc for the full contract. TODO: implement.
    """
    return 0
