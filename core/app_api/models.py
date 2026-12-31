"""A phone the RefMate app is signed in on (#746)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

PUSH_TOKEN_MAX = 1024


class AppDeviceQuerySet(models.QuerySet):
    def live(self):
        return self.filter(revoked_at__isnull=True, user__is_active=True)

    def taking_push(self):
        """The devices a push may go to: signed in, with notifications on in the app."""
        return self.live().filter(push_token__isnull=False)


class AppDevice(models.Model):
    """One sign-in of the app on one phone: its page session, and a token once it has asked for
    one. With a token it outlives that session. It ends when the session signs out, when the
    person signs it out on their profile page or when the account is deactivated.
    ``push_token`` is the person's opt-in to push: they switch it on and off in the app.

    The app's secret and the session are kept only as SHA-256 hashes (both are long random
    values). Change a device through ``core.app_api.devices``."""

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iPhone"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="app_devices"
    )
    platform = models.CharField(max_length=10, choices=Platform.choices)
    app_version = models.CharField(max_length=20, blank=True)
    #: None when only the page in the app is signed in, without notifications.
    token_hash = models.CharField(max_length=64, null=True, blank=True, unique=True)
    push_token = models.CharField(max_length=PUSH_TOKEN_MAX, null=True, blank=True, unique=True)
    #: The phone's public key and secret for encrypting messages (``push.webpush``), base64url.
    push_key = models.CharField(max_length=90, blank=True, default="", db_default="")
    push_secret = models.CharField(max_length=24, blank=True, default="", db_default="")
    session_hash = models.CharField(max_length=64, blank=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = AppDeviceQuerySet.as_manager()

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.get_platform_display()} device {self.pk}"
