"""One publish state for every calendar item (P-C19; E section 1, VIS-1 a).

An item has *working* values (what staff edit) and, once published, a *published snapshot*:
what teams, referees and the public see, and what the notifications are built from. Only
Publish moves values from "saved" to "seen". States:

* ``draft`` (shown as "Not published"): never published (``published_at`` empty); nobody
  outside the organizers sees it;
* ``published``: the snapshot equals the working values;
* ``published, changed since`` (``changed``): they differ.

A published item without a snapshot (written outside the services) reads its working values,
so it counts as ``published``.

An item class provides ``published_at``, ``published_snapshot`` (JSON or null) and
``publish_snapshot()`` (the working values as a snapshot dict) and, optionally,
``SNAPSHOT_LABELS`` (snapshot key -> words for the "what changed" text). Matches call
``state_from`` with their own snapshot (``soccer.publish.snapshot`` becomes an adapter, lane P2).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import Q, prefetch_related_objects
from django.utils import timezone
from django.utils.translation import gettext_noop

DRAFT = "draft"
PUBLISHED = "published"
CHANGED = "changed"
# Staff pages show them in English; ``{% publish_words %}`` translates them for a script.
STATE_LABELS = {
    DRAFT: gettext_noop("Not published"),
    PUBLISHED: gettext_noop("Published"),
    CHANGED: gettext_noop("Published, changed since"),
}
#: The pill colour of each state (``{% publish_pill %}``).
STATE_TONES = {DRAFT: "mute", PUBLISHED: "ok", CHANGED: "warn"}
#: A match calls its never-published state ``internal`` (``soccer.publish.snapshot``); it reads
#: the same as a calendar item's.
_SAME_AS = {"internal": DRAFT}


def label(state: str) -> str:
    """The words of a match's or calendar item's publish state."""
    return STATE_LABELS[_SAME_AS.get(state, state)]


def tone(state: str) -> str:
    return STATE_TONES[_SAME_AS.get(state, state)]


PUBLISH = "publish"
REPUBLISH = "republish"
UNPUBLISH = "unpublish"
ACTIONS = (PUBLISH, REPUBLISH, UNPUBLISH)


def _same(snapshot: dict, current: dict) -> bool:
    """Equal, ignoring keys a snapshot written before they existed does not have."""
    return snapshot == current or {k: v for k, v in current.items() if k in snapshot} == snapshot


def state_from(*, published: bool, snapshot: dict | None, current: dict) -> str:
    """The state of an item from its published flag, snapshot and current snapshot."""
    if not published:
        return DRAFT
    if snapshot is None or _same(snapshot, current):
        return PUBLISHED
    return CHANGED


def published(item) -> dict | None:
    """The item's published snapshot as compared with its working values: an item may leave
    out staff-only parts (``without_seats`` of a calendar item: who is seated)."""
    strip = getattr(item, "without_seats", None)
    return strip(item.published_snapshot) if strip else item.published_snapshot


def state(item) -> str:
    return state_from(
        published=item.published_at is not None,
        snapshot=published(item),
        current=item.publish_snapshot() if item.published_snapshot is not None else {},
    )


def snapshot_of(item) -> dict:
    return item.publish_snapshot()


def changed_keys(old: dict | None, new: dict | None, labels) -> list[str]:
    """Snapshot keys (in ``labels`` order) whose values differ; all of them when a side is
    missing."""
    if old is None or new is None:
        return list(labels)
    # Older snapshots cannot describe fields added after they were published.
    return [key for key in labels if key in old and old.get(key) != new.get(key)]


def differences(item) -> list[str]:
    """Readable names of the working values that differ from what people see."""
    if state(item) != CHANGED:
        return []
    labels = item.SNAPSHOT_LABELS
    keys = changed_keys(published(item), item.publish_snapshot(), labels)
    return list(dict.fromkeys(labels[key] for key in keys))


def discard(item) -> list[str]:
    """ "Reset to published version": put the working values back to the published snapshot. Returns the
    readable names of what differed (nothing changed: nothing is written). The item class
    provides ``restore_snapshot(snapshot)``, which writes through its own save path."""
    words = differences(item)
    if not words:
        return []
    item.restore_snapshot(item.published_snapshot)
    return words


@dataclass(frozen=True)
class EventState:
    event: object
    state: str


def event_states(tournament, *, between=None) -> list[EventState]:
    """The tournament's team events with their publish state; ``between`` (from, until): only
    those that start in that time, or do so as published."""
    from core.models import TeamEvent

    # A draft that was called off has nothing to publish; a published one tells its cancel.
    rows = TeamEvent.objects.filter(tournament=tournament).exclude(
        status=TeamEvent.Status.CANCELLED, published_at__isnull=True
    )
    if between is not None:
        # A published item that was moved starts at its published time for everyone else.
        first, last = (t.astimezone(datetime.UTC).isoformat() for t in between)
        rows = rows.filter(
            Q(starts_at__range=between)
            | Q(published_snapshot__start__gte=first, published_snapshot__start__lte=last)
        )
    events = list(rows)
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
    return [EventState(e, state(e)) for e in events]


def set_published(items, action: str, *, now=None) -> list:
    """Publish, republish or unpublish ``items`` and return the ones that changed.

    * ``publish``: a draft becomes published with a fresh snapshot; a published item with
      changes publishes them; an unchanged published item is left alone.
    * ``republish``: only published items with changes.
    * ``unpublish``: published items go back to draft.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown publishing action {action!r}")
    now = now or timezone.now()
    done = []
    for item in items:
        current_state = state(item)
        if action == UNPUBLISH:
            if current_state == DRAFT:
                continue
            item.published_at, item.published_snapshot = None, None
        elif action == REPUBLISH:
            if current_state != CHANGED:
                continue
            item.published_at, item.published_snapshot = now, item.publish_snapshot()
        else:
            if current_state == PUBLISHED and item.published_snapshot is not None:
                continue
            item.published_at, item.published_snapshot = now, item.publish_snapshot()
        item.save(update_fields=["published_at", "published_snapshot", "updated_at"])
        done.append(item)
    return done
