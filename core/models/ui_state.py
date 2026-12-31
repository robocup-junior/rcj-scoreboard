"""Per-user and per-tournament UI state: pending toasts, preferences, dismissed to-dos, and the
site admins' acknowledged tasks."""

from django.db import models

from core.models.tournament import Tournament


class PendingToast(models.Model):
    """Cross-user flash message, drained on the recipient's next request."""

    class Level(models.TextChoices):
        INFO = "info", "Info"
        SUCCESS = "success", "Success"
        WARNING = "warning", "Warning"
        ERROR = "error", "Error"

    recipient = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="pending_toasts"
    )
    level = models.CharField(max_length=16, choices=Level.choices)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["recipient", "delivered_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(level__in=["info", "success", "warning", "error"]),
                name="core_pendingtoast_level_in_choices",
            )
        ]

    def __str__(self):
        return (
            f"PendingToast({self.recipient.email}, {self.level}, "
            f"created={self.created_at:%Y-%m-%d %H:%M})"
        )


class UserPreference(models.Model):
    """Per-user, per-tournament UI state (e.g. a list's saved filters). Not audited: personal.
    ``tournament`` is null for a site-wide page (the template library)."""

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="preferences")
    tournament = models.ForeignKey(
        Tournament,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="user_preferences",
    )
    key = models.CharField(max_length=64)
    value = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament", "key"], name="core_userpreference_user_tournament_key"
            ),
            models.UniqueConstraint(
                fields=["user", "key"],
                condition=models.Q(tournament__isnull=True),
                name="core_userpreference_user_key_site",
            ),
        ]

    def __str__(self):
        return f"UserPreference({self.user_id}, {self.tournament_id}, {self.key})"


class TodoDismissal(models.Model):
    """A to-do item a host chose not to do (#386). ``key`` is the engine's stable item key.

    Stored per tournament, so every host sees the same list. Deleting the row undoes it.
    """

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="todo_dismissals"
    )
    key = models.CharField(max_length=160)
    dismissed_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    dismissed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_tododismissal_tournament_key"
            )
        ]

    def __str__(self):
        return f"TodoDismissal({self.tournament_id}, {self.key})"


class SiteTaskAck(models.Model):
    """A site admin acknowledged one problem of the start page's site tasks
    (``core.site_tasks``). ``key`` is the problem's stable key. Shared by every site admin;
    deleting the row undoes it, and the timed work deletes it once the problem is solved, so
    the problem comes back when it happens again."""

    key = models.CharField(max_length=160, unique=True)
    acked_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    acked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"SiteTaskAck({self.key})"
