"""One publish state for every calendar item.

An item has *working* values (what staff edit) and, once published, a *published snapshot*:
what teams, referees and the public see, and what the notifications are built from. Only
Publish moves values from "saved" to "seen". States:

* ``draft`` (shown as "Not published"): never published, or unpublished; nobody
  outside the organizers sees it;
* ``published``: the snapshot equals the working values;
* ``published, changed since`` (``changed``): they differ.

A published item without a snapshot (written outside the services) reads its working values,
so it counts as ``published``.

An item class (``TeamEvent``, ``Match``) provides ``is_published``, ``published_snapshot`` (JSON
or null), ``publish_snapshot()`` (the working values as a snapshot dict) and ``SNAPSHOT_LABELS``
(snapshot key -> words for the "what changed" text).
"""

from __future__ import annotations

from django.utils import timezone

DRAFT = "draft"
PUBLISHED = "published"
CHANGED = "changed"
STATE_LABELS = {
    DRAFT: "Not published",
    PUBLISHED: "Published",
    CHANGED: "Published, changed since",
}
#: The pill colour of each state (``{% publish_pill %}``).
STATE_TONES = {DRAFT: "mute", PUBLISHED: "ok", CHANGED: "warn"}
#: A match calls its never-published state ``internal`` (``Match.publish_state``); it reads the
#: same as a calendar item's.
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


def same(snapshot: dict, current: dict) -> bool:
    """Equal on the keys both have: an older snapshot lacks what was added since, and a row read
    for a count may leave out what it did not load."""
    return all(current[key] == value for key, value in snapshot.items() if key in current)


def published(item) -> dict | None:
    """The item's published snapshot as compared with its working values: an item may leave
    out staff-only parts (``without_seats`` of a calendar item: who is seated)."""
    strip = getattr(item, "without_seats", None)
    return strip(item.published_snapshot) if strip else item.published_snapshot


def state(item) -> str:
    if not item.is_published:
        return DRAFT
    seen = published(item)
    if seen is None or same(seen, item.publish_snapshot()):
        return PUBLISHED
    return CHANGED


def differences(item) -> list[str]:
    """Readable names of the working values that differ from what people see, in the order of
    ``SNAPSHOT_LABELS``; all of them for an item without a snapshot."""
    old, new = published(item), item.publish_snapshot()
    return list(
        dict.fromkeys(
            words
            for key, words in item.SNAPSHOT_LABELS.items()
            if old is None or (key in old and key in new and old[key] != new[key])
        )
    )


def discard(item) -> list[str]:
    """ "Reset to published version": put the working values back to the published snapshot. Returns the
    readable names of what differed (nothing changed: nothing is written). The item class
    provides ``restore_snapshot(snapshot)``, which writes through its own save path."""
    if state(item) != CHANGED:
        return []
    words = differences(item)
    item.restore_snapshot(item.published_snapshot)
    return words


def set_published(items, action: str) -> list:
    """Publish, republish or unpublish ``items`` and return the ones that changed.

    * ``publish``: a draft becomes published with a fresh snapshot; a published item with
      changes publishes them; an unchanged published item is left alone.
    * ``republish``: only published items with changes.
    * ``unpublish``: published items go back to draft.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown publishing action {action!r}")
    now = timezone.now()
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
