"""The record of each database backup run (``manage.py backup_nightly``)."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy


class BackupRun(models.Model):
    """One run of ``backup_nightly``: scheduled by cron, or started on the backup page."""

    class Kind(models.TextChoices):
        DAILY = "daily", _("Daily")
        HOURLY = "hourly", _("Hourly")
        LIVE = "live", _("Every five minutes")
        MANUAL = "manual", _("Manual")

    class Status(models.TextChoices):
        RUNNING = "running", pgettext_lazy("backup", "Running")
        OK = "ok", pgettext_lazy("backup", "Saved")
        FAILED = "failed", pgettext_lazy("backup", "Failed")

    kind = models.CharField(max_length=8, choices=Kind.choices)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    #: Who pressed "Back up now"; empty for the cron jobs.
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    file_name = models.CharField(max_length=100, blank=True)
    size = models.PositiveBigIntegerField(null=True, blank=True)
    uploaded = models.BooleanField(default=False)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [models.Index(fields=["kind", "status", "-started_at"])]
        constraints = [
            # The guard behind "Back up now": a second press while one runs cannot add a row.
            models.UniqueConstraint(
                fields=["kind"],
                condition=Q(kind="manual", status="running"),
                name="core_backuprun_one_manual_running",
            )
        ]

    def __str__(self):
        return f"{self.get_kind_display()} backup {self.started_at:%Y-%m-%d %H:%M} UTC"

    @property
    def duration(self):
        return self.finished_at - self.started_at if self.finished_at else None

    def finish(self, error: str = "") -> None:
        self.status = self.Status.FAILED if error else self.Status.OK
        self.error = error
        self.finished_at = timezone.now()
        self.save()
