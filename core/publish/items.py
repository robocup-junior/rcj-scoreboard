"""Calendar items that can be published, other than matches: the adapter seam (P-P1, P-P2).

Matches are counted here from ``soccer.publish.snapshot``. Events (``TeamEvent``) get the same three
states (draft, published, changed since) from ``core.publish.state`` (lane C2, P-C19, step 3).
Everything the publish bar, the to-do and the publish pop-up need about events goes through
:func:`event_states`, the only place that knows the module.

The shape this is written against (PLAN-WAVE2 P-C19, E-page13 section 1), checked against the
module since it is forward at step 8::

    core.publish.state.state(item) -> "draft" | "published" | "changed"

Events go through the publish pop-up like matches (P-P4): ``items`` on the preview and publish
views, ``event:<pk>`` keys in ``publish_notice.apply``, and the event form's status line opens it
(``calendar/?publish=event:<pk>``). Who an event is for comes from ``core.audience`` (the
prefetch below is what ``publish_snapshot`` reads for an event written with scope fields only).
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
    """``core.publish.state`` (``None`` on a build without P-C19)."""
    try:
        return importlib.import_module("core.publish.state")  # SEAM 1: module name
    except ModuleNotFoundError as exc:
        if exc.name == "core.publish.state":
            return None
        raise


def event_states(tournament) -> list[EventState]:
    """The tournament's team events with their publish state (``[]`` without P-C19)."""
    module = _publish_state_module()
    if module is None:
        return []
    from django.db.models import prefetch_related_objects

    from core.models import TeamEvent

    # A draft that was called off has nothing to publish; a published one tells its cancel.
    events = list(
        TeamEvent.objects.filter(tournament=tournament).exclude(
            status=TeamEvent.Status.CANCELLED, published_at__isnull=True
        )
    )
    # ``state`` compares a snapshot with the working values, which read these (one query
    # each, and none while nothing is published).
    compared = [e for e in events if e.published_snapshot is not None]
    if compared:
        prefetch_related_objects(
            compared,
            "leagues",
            "teams",
            "staff_referees",
            "staff_users",
            "fields",
            "teameventuser_set",
            "teameventreferee_set",
        )
    return [EventState(e, module.state(e)) for e in events]  # SEAM 2: ``state(item)``


def event_counts(tournament) -> tuple[int, int]:
    """``(draft events, events changed since publishing)``."""
    states = [s.state for s in event_states(tournament)]
    return states.count(DRAFT), states.count(CHANGED)
