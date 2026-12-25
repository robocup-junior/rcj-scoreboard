"""Toasts raised for a user in another request, shown on the next page they open."""

import logging

from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.utils import timezone

from core.models import PendingToast

logger = logging.getLogger(__name__)

_LEVEL_MAP = {
    "info": message_constants.INFO,
    "success": message_constants.SUCCESS,
    "warning": message_constants.WARNING,
    "error": message_constants.ERROR,
}

# Excess rows stay undelivered and drain across later requests.
_DRAIN_BATCH_SIZE = 50


def toast(users, *texts, level=PendingToast.Level.INFO, once="") -> None:
    """Show each of ``texts`` to each of ``users`` on the next page they open. ``once`` leaves out
    a text for someone who was told it before: ``"waiting"`` while they have not seen it yet,
    ``"ever"`` also after."""
    users = list(users)
    told = set()
    if once:
        same = PendingToast.objects.filter(recipient__in=users, text__in=texts)
        if once == "waiting":
            same = same.filter(delivered_at__isnull=True)
        told = set(same.values_list("recipient_id", "text"))
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=level, text=text)
        for user in users
        for text in texts
        if (user.pk, text) not in told
    )


def _claim_pending_toasts(candidate_ids, *, now):
    """Per-row CAS (``UPDATE ... WHERE delivered_at IS NULL``): overlapping drains win disjoint rows."""
    won_ids = [
        pk
        for pk in candidate_ids
        if PendingToast.objects.filter(pk=pk, delivered_at__isnull=True).update(delivered_at=now)
    ]
    if not won_ids:
        return []
    return list(PendingToast.objects.filter(pk__in=won_ids).order_by("created_at"))


def pending_toasts(request):
    """Context processor: drain undelivered PendingToasts into messages; at-most-once (a failed
    render loses them)."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}

    candidate_ids = list(
        PendingToast.objects.filter(recipient=user, delivered_at__isnull=True)
        .order_by("created_at")
        .values_list("pk", flat=True)[:_DRAIN_BATCH_SIZE]
    )
    for row in _claim_pending_toasts(candidate_ids, now=timezone.now()):
        level = _LEVEL_MAP.get(row.level)
        if level is None:
            # Only reachable via a pre-constraint row or a constraint regression.
            logger.error(
                "PendingToast pk=%s has unknown level %r; rendering as INFO.", row.pk, row.level
            )
            level = message_constants.INFO
        messages.add_message(request, level, row.text)
    return {}
