"""Site-wide settings: one row, changed by site admins in Django admin (#753)."""

from django.core.exceptions import ValidationError
from django.db import models

#: The primary key of the one row.
SITE_SETTINGS_PK = 1


def _push_value(label, help_text="", max_length=200):
    return models.CharField(
        label, max_length=max_length, blank=True, default="", db_default="", help_text=help_text
    )


class SiteSettings(models.Model):
    """The settings of the whole site. Without the row every setting has its default; saving
    always writes the row ``SITE_SETTINGS_PK``."""

    archive_deletes_data = models.BooleanField(
        "archiving deletes personal data",
        default=False,
        db_default=False,
        help_text=(
            "On: archiving a tournament deletes for good the Discord handles and phone numbers "
            "of team contacts who did not agree to keep them, the personal details of volunteers "
            'who did not tick "Retain my data", unsent application drafts, proofs of travel and '
            "the e-mail addresses of visitors who follow teams, and the Archive page offers to "
            "delete what an earlier archive kept. Off: archiving only makes the tournament "
            "read-only and drops its queued messages."
        ),
    )
    mail_sending_enabled = models.BooleanField(
        "send messages",
        default=False,
        db_default=False,
        help_text=(
            "On: the scheduler sends the queued messages (notifications, scheduled messages, "
            "retries). Off: messages are still queued and listed under Outgoing messages, but none "
            "goes out. This stops the outbox (scheduled and queued messages), not a message a "
            "person sends from a page, such as a sign-in link or a reply. Messages leave the "
            "server only when this is on and the server runs with RCJ_PRODUCTION=1; otherwise "
            "they are only marked sent (test mode)."
        ),
    )

    # The Firebase project of the RefMate app's push notifications (#746). All but the key are
    # public: the app reads them from ``/api/v1/app/session/``.
    push_project_id = _push_value("project ID")
    push_sender_id = _push_value("sender ID", "The project number, under Cloud Messaging.")
    push_android_api_key = _push_value("Android: API key")
    push_android_app_id = _push_value("Android: app ID")
    push_ios_api_key = _push_value("iPhone: API key")
    push_ios_app_id = _push_value("iPhone: app ID")
    push_ios_bundle_id = _push_value("iPhone: bundle ID")
    #: Encrypted (``core.notifications.push.config``), left out of the change log.
    push_service_account = models.TextField(blank=True, default="", db_default="", editable=False)
    push_service_account_label = models.CharField(
        "service account key in use",
        max_length=300,
        blank=True,
        default="",
        db_default="",
        editable=False,
    )

    class Meta:
        verbose_name = verbose_name_plural = "site settings"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pk=SITE_SETTINGS_PK), name="core_sitesettings_one_row"
            )
        ]

    def __str__(self):
        return "Site settings"

    def save(self, *args, **kwargs):
        self.pk = SITE_SETTINGS_PK
        super().save(*args, **kwargs)

    def clean(self):
        """A platform has all its push values or none, or its app would silently get no push."""
        shared = {"push_project_id", "push_sender_id"}
        for prefix in ("push_android_", "push_ios_"):
            own = {f.name for f in self._meta.fields if f.name.startswith(prefix)}
            if any(getattr(self, name) for name in own):
                missing = [name for name in sorted(own | shared) if not getattr(self, name)]
                if missing:
                    raise ValidationError(
                        dict.fromkeys(missing, "Needed for push on this kind of phone.")
                    )

    @classmethod
    def load(cls) -> SiteSettings:
        """The row, or one with the defaults."""
        return cls.objects.filter(pk=SITE_SETTINGS_PK).first() or cls(pk=SITE_SETTINGS_PK)

    @classmethod
    def sends_mail(cls) -> bool:
        """Whether the outbox sends mail (``mail_sending_enabled``)."""
        return cls.objects.filter(mail_sending_enabled=True).exists()

    @classmethod
    def deletes_data(cls) -> bool:
        """Whether archiving deletes personal data (``archive_deletes_data``)."""
        return cls.objects.filter(archive_deletes_data=True).exists()
