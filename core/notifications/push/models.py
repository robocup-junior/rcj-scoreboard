"""One push message to one device: the queue, and the log of what was sent (#746)."""

from __future__ import annotations

from django.db import models
from django.db.models import Q
from django.utils import timezone


class PushDeliveryQuerySet(models.QuerySet):
    def unsent(self):
        return self.filter(status__in=[PushDelivery.Status.QUEUED, PushDelivery.Status.SENDING])


class PushDelivery(models.Model):
    """A notice for one device. Push has its own table, so no page, counter or resend button
    that reads ``OutboundEmail`` can take one for a mail. A person with two phones gets one row
    for each: a phone that fails is retried alone. ``notice_key`` is the same on those rows."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        ERROR = "error", "Failed"
        DROPPED = "dropped", "Not sent"

    #: How the reason starts when only this phone is the problem.
    TOKEN_REFUSED = "The device no longer takes notifications"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="push_deliveries"
    )
    device = models.ForeignKey(
        "core.AppDevice", on_delete=models.CASCADE, related_name="push_deliveries"
    )
    #: ``OutboundEmail.Kind`` reminder or change; the content fields mean the same as there.
    kind = models.CharField(max_length=20)
    types = models.JSONField(default=list, blank=True)
    subject = models.CharField(max_length=255)
    payload = models.JSONField(default=dict, blank=True)
    for_referee = models.BooleanField(default=False)
    item_key = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    reason = models.CharField(max_length=255, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    send_after = models.DateTimeField(default=timezone.now)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    notice_key = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    objects = PushDeliveryQuerySet.as_manager()

    class Meta:
        ordering = ["pk"]
        indexes = [
            models.Index(
                fields=["send_after"],
                condition=Q(status__in=["queued", "sending"]),
                name="core_push_due_idx",
            ),
            models.Index(
                fields=["sent_at"], condition=Q(sent_at__isnull=False), name="core_push_sent_idx"
            ),
        ]

    def __str__(self):
        return f"Push {self.kind} {self.pk} ({self.get_status_display()})"

    @classmethod
    def last_problem(cls) -> str:
        """The newest failure of the last 7 days that is not about a single phone, or ""."""
        week = timezone.now() - timezone.timedelta(days=7)
        row = (
            cls.objects.filter(status=cls.Status.ERROR, created_at__gt=week)
            .exclude(reason__startswith=cls.TOKEN_REFUSED)
            .order_by("-created_at")
            .first()
        )
        return f"{row.created_at:%Y-%m-%d %H:%M} UTC: {row.reason}" if row else ""

    @property
    def to_email(self) -> str:
        """The person the notice is for: their account's address."""
        return self.device.user.email.lower()
