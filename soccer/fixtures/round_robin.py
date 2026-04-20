"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.
    """
    raise NotImplementedError  # filled in by later tasks
