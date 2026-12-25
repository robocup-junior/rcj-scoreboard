"""Putting planned notices on the push queue, one row per device (#746)."""

from __future__ import annotations

from collections import defaultdict

from django.db.models import Q

from core.models import AppDevice, OutboundEmail, PushDelivery


def anyone_takes_push() -> bool:
    return AppDevice.objects.taking_push().exists()


def changes_since(tournament, since) -> list[str]:
    """The account address of each change notice pushed or queued since ``since``: one entry per
    notice and person, however many phones it went to."""
    waiting = [PushDelivery.Status.QUEUED, PushDelivery.Status.SENDING]
    rows = (
        PushDelivery.objects.filter(
            Q(sent_at__gt=since) | Q(status__in=waiting, created_at__gt=since),
            tournament=tournament,
            kind=OutboundEmail.Kind.CHANGE,
        )
        .order_by()
        .values_list("device__user__email", "notice_key")
        .distinct()
    )
    return [email.lower() for email, _key in rows]


def enqueue(tournament, wanted) -> None:
    """Queue each planned notice for every device of its person that takes push. A notice that
    is queued already is left alone, like a mail's."""
    from core.notifications.planner import fit_key

    if not wanted:
        return
    people = {notice.to_email for notice in wanted}
    devices = defaultdict(list)
    for pk, email in AppDevice.objects.taking_push().values_list("pk", "user__email"):
        if email.lower() in people:
            devices[email.lower()].append(pk)
    PushDelivery.objects.bulk_create(
        [
            PushDelivery(
                tournament=tournament,
                device_id=device,
                kind=notice.kind,
                types=notice.types,
                subject=notice.subject,
                payload=notice.payload,
                for_referee=notice.for_referee,
                item_key=notice.item_key,
                send_after=notice.send_after,
                dedupe_key=fit_key(f"push:{device}:{notice.dedupe_key}"),
                notice_key=notice.dedupe_key,
            )
            for notice in wanted
            for device in devices[notice.to_email]
        ],
        ignore_conflicts=True,
    )
