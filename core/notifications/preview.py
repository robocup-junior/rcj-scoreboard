"""What saving a notification setting (or a reminder rule) would do, before it is saved.

A dry run of the planner under the settings as they would be (``plan_tournament(...,
dry_run=True, conf=candidate)``), compared with a dry run under the saved ones:

* ``due_now``: the mails that would go out at once and would not without the change;
* ``queued``: every reminder that would be queued at all, and when the first one leaves.

Nothing is written. The settings page and, later, the reminder editors show this in a red
in-page confirmation (S17 a, MAIL-25 a, MAIL-26 b).
"""

from __future__ import annotations

import datetime
from copy import deepcopy
from dataclasses import dataclass, field

from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications.audience import audience
from core.notifications.items import all_items
from core.notifications.models import CHANNEL_EMAIL
from core.notifications.outbox import _drop_reason
from core.notifications.planner import plan_tournament, tournament_tz
from core.notifications.wording import fmt_when

SHOWN = 5  # subjects named in the confirmation


@dataclass
class Preview:
    due_now: list = field(default_factory=list)  # unsaved OutboundEmail rows
    queued_count: int = 0
    first_when: datetime.datetime | None = None
    first_label: str = ""

    @property
    def subjects(self) -> list[str]:
        return [mail.subject for mail in self.due_now[:SHOWN]]

    @property
    def more(self) -> int:
        return max(0, len(self.due_now) - SHOWN)

    def __bool__(self) -> bool:
        return bool(self.due_now)


def _plans(tournament, now, conf):
    if conf is None or not conf.enabled:
        return []
    return plan_tournament(tournament, now, dry_run=True, conf=conf)


def _eligible_queued(tournament, now, conf, rows):
    if conf is None or not conf.enabled or not rows:
        return {}
    recipients = audience(tournament, conf=conf)
    items = {item.key: item for item in all_items(tournament)}
    ready = {}
    for original in rows:
        delivery = deepcopy(original)
        if not _drop_reason(delivery, now, conf=conf, recipients=recipients, items=items):
            ready[delivery.pk] = delivery
    return ready


def preview(tournament, candidate: NotificationSettings, now=None) -> Preview:
    """``candidate`` is the settings as they would be saved (not yet saved)."""
    now = now or timezone.now()
    saved = NotificationSettings.objects.filter(tournament=tournament).first()
    before = {
        mail.dedupe_key for plan in _plans(tournament, now, saved) for mail in plan.deliveries
    }
    plans = _plans(tournament, now, candidate)
    result = Preview(
        due_now=[
            mail
            for plan in plans
            for mail in plan.deliveries
            if mail.dedupe_key not in before and mail.kind in ("reminder", "change")
        ]
    )
    queued = list(
        OutboundEmail.objects.filter(
            tournament=tournament,
            channel=CHANNEL_EMAIL,
            kind__in=OutboundEmail.NOTIFICATION_KINDS,
            status=OutboundEmail.Status.QUEUED,
            send_after__lte=now,
        )
    )
    previously_ready = _eligible_queued(tournament, now, saved, queued)
    candidate_ready = _eligible_queued(tournament, now, candidate, queued)
    planned_keys = {mail.dedupe_key for mail in result.due_now if mail.dedupe_key}
    result.due_now.extend(
        mail
        for pk, mail in candidate_ready.items()
        if pk not in previously_ready
        and (not mail.dedupe_key or mail.dedupe_key not in planned_keys)
    )
    if candidate.reminders_enabled:
        upcoming = [entry for plan in plans for entry in plan.upcoming]
        result.queued_count = len(upcoming)
        if upcoming:
            result.first_when = min(entry.when for entry in upcoming)
            result.first_label = fmt_when(result.first_when, tournament_tz(tournament))
    return result
