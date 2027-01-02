"""What a Publish tells people: the three buttons of the publish pop-up (MAIL-C a, P-P1).

* ``batch`` ("Wait for batching", the default): nothing extra. The planner finds the new
  snapshots on its next pass and sends one change notice per person at the end of the
  batching window.
* ``now`` ("Send now"): the published items' change notices are released at once, together
  with whatever else is already waiting for the same person.
* ``none`` ("Don't notify"): everyone is brought up to date silently. The people's last known
  state of the published items becomes the new state, so no notice is ever sent for it.

Both work on the planner's own per-person rows (``NotifiedItemState``) after a dry run of the
planner, once per channel (e-mail and push). Rows are matched by the item keys of the published
matches (``soccer.match:<pk>:<team>`` and ``soccer.assign:<pk>:<referee>``) and of the published
events (``event:<pk>``), so one pop-up answers for both.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

BATCH = "batch"
NOW = "now"
NONE = "none"
NOTICES = (BATCH, NOW, NONE)


def match_item_keys(state_key: str) -> int | None:
    """The match pk an item key belongs to, or ``None`` for any other kind of item."""
    kind, _, rest = state_key.partition(":")
    if kind not in ("soccer.match", "soccer.assign"):
        return None
    head = rest.partition(":")[0]
    return int(head) if head.isdigit() else None


def event_item_key(state_key: str) -> int | None:
    """The event pk an item key belongs to (``event:<pk>``), or ``None``."""
    kind, _, rest = state_key.partition(":")
    return int(rest) if kind == "event" and rest.isdigit() else None


def apply(tournament, notice: str, match_pks, *, event_pks=(), now=None) -> int:
    """Carry out ``notice`` for the matches and events just published; returns the rows it
    touched."""
    if notice not in NOTICES:
        raise ValueError(f"unknown notice {notice!r}")
    if notice == BATCH:
        return 0
    from core.notifications import planner
    from core.notifications.models import CHANNEL_EMAIL, CHANNEL_PUSH, NotifiedItemState

    now = now or timezone.now()
    wanted, wanted_events = set(match_pks), set(event_pks)
    channels = (CHANNEL_EMAIL, CHANNEL_PUSH)
    rows = [
        st
        for channel in channels
        for plan in planner.plan_tournament(tournament, now, dry_run=True, channel=channel)
        for st in plan.pending_changes
        if st.pending_since is not None
        and (match_item_keys(st.item_key) in wanted or event_item_key(st.item_key) in wanted_events)
    ]
    if not rows:
        return 0
    conf = tournament.notification_settings
    release = now - datetime.timedelta(minutes=conf.batch_minutes + 1)
    with transaction.atomic():
        for st in rows:
            fields = {
                "title": st.title,
                "current_fp": st.current_fp,
                "notified_fp": st.notified_fp,
                "pending_since": st.pending_since,
            }
            if notice == NONE:
                fields["notified_fp"] = st.current_fp
                fields["pending_since"] = None
            else:
                fields["pending_since"] = release
            NotifiedItemState.objects.update_or_create(
                tournament=tournament,
                email=st.email,
                channel=st.channel,
                item_key=st.item_key,
                defaults=fields,
            )
    if notice == NOW:
        for channel in channels:
            planner.plan_tournament(tournament, now, channel=channel)
    return len(rows)
