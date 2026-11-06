"""Calendar items that can be published, other than matches: the adapter seam (P-P1, P-P2).

Matches are counted here from ``soccer.published``. Events (``TeamEvent``) get the same three
states (draft, published, changed since) from ``core.publish_state`` (lane C2, P-C19), which is
not on this branch yet. Everything the publish bar, the to-do and the publish pop-up need about
events goes through :func:`event_states`, the only place that knows the module exists.

The shape this is written against (PLAN-WAVE2 P-C19, E-page13 section 1)::

    core.publish_state.state(item) -> "draft" | "published" | "changed"

Until the module is merged forward ``event_states`` returns nothing, so the bar counts matches
only. When it lands, check the two names marked SEAM below against it; nothing else changes.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass

DRAFT = "draft"
PUBLISHED = "published"
CHANGED = "changed"


@dataclass(frozen=True)
class EventState:
    event: object
    state: str


def _publish_state_module():
    """``core.publish_state`` or ``None`` while P-C19 has not merged forward."""
    try:
        return importlib.import_module("core.publish_state")  # SEAM 1: module name
    except ModuleNotFoundError as exc:
        if exc.name == "core.publish_state":
            return None
        raise


def event_states(tournament) -> list[EventState]:
    """The tournament's team events with their publish state; ``[]`` before P-C19."""
    module = _publish_state_module()
    if module is None:
        return []
    from core.models import TeamEvent

    events = TeamEvent.objects.filter(tournament=tournament)
    return [EventState(e, module.state(e)) for e in events]  # SEAM 2: ``state(item)``


def event_counts(tournament) -> tuple[int, int]:
    """``(draft events, events changed since publishing)``."""
    states = [s.state for s in event_states(tournament)]
    return states.count(DRAFT), states.count(CHANGED)
