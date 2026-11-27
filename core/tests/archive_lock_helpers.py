"""What the archive lock suites share: unsafe methods, the no-write snapshot, archiving."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from django.apps import apps
from django.core import mail
from django.core.signals import request_finished
from django.db import close_old_connections

UNSAFE = ("post", "put", "patch", "delete")


def unsafe_methods(view) -> tuple[str, ...]:
    """The unsafe methods ``view`` has a handler for (what ``archive_lock`` locks)."""
    return tuple(m for m in UNSAFE if m in view.http_method_names and hasattr(view, m))


# Snapshotting these would only see the test's own logins.
_STATE_IGNORED = {"sessions.session"}


def db_state() -> dict[str, dict]:
    state = {}
    for model in apps.get_models(include_auto_created=True):
        meta = model._meta
        if meta.proxy or not meta.managed or meta.label_lower in _STATE_IGNORED:
            continue
        pk = meta.pk.attname
        state[meta.label_lower] = {row[pk]: row for row in model._base_manager.values()}
    return state


def db_changes(before: dict, after: dict) -> list[str]:
    out = []
    for label, rows in before.items():
        now = after[label]
        if rows == now:
            continue
        added = len(now.keys() - rows.keys())
        removed = len(rows.keys() - now.keys())
        changed = sorted(
            {
                field
                for pk in rows.keys() & now.keys()
                for field, value in rows[pk].items()
                if now[pk][field] != value
            }
        )
        out.append(f"{label}: +{added} -{removed} changed {changed}")
    return out


def media_state(root) -> dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_size for p in root.rglob("*") if p.is_file()}


@dataclass
class Snapshot:
    """The database, MEDIA_ROOT and the mail outbox, to prove a request wrote nothing."""

    media_root: object

    def __post_init__(self):
        self.db = db_state()
        self.media = media_state(self.media_root)
        self.outbox = len(mail.outbox)

    def changes(self) -> list[str]:
        out = db_changes(self.db, db_state())
        media = media_state(self.media_root)
        out += [f"MEDIA_ROOT: new file {name}" for name in sorted(media.keys() - self.media.keys())]
        out += [f"MEDIA_ROOT: removed {name}" for name in sorted(self.media.keys() - media.keys())]
        if len(mail.outbox) != self.outbox:
            out.append(f"mail: {len(mail.outbox) - self.outbox} message(s) sent")
        return out


def request(client, method: str, url: str, data=None, **extra):
    """One request that is NOT rolled back (unlike the matrix's ``send``): a write that slips
    past the lock must show up in the snapshot."""
    response = getattr(client, method)(url, data if data is not None else {}, **extra)
    if response.streaming:  # see ``send`` in the access matrix
        request_finished.disconnect(close_old_connections)
        try:
            response.close()
        finally:
            request_finished.connect(close_old_connections)
    return response


def set_archived(tournament, archived: bool):
    tournament.is_archived = archived
    tournament.save()


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """The sweep sends a lot from one address; keep the per-process rate counters out of it."""
    from django.core.cache import cache

    cache.clear()
