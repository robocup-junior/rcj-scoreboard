"""Site-wide settings: one row, changed by site admins in Django admin (#753)."""

from django.db import models

#: The primary key of the one row.
SITE_SETTINGS_PK = 1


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

    @classmethod
    def sends_mail(cls) -> bool:
        """Whether the outbox sends mail (``mail_sending_enabled``)."""
        return cls.objects.filter(mail_sending_enabled=True).exists()

    @classmethod
    def deletes_data(cls) -> bool:
        """Whether archiving deletes personal data (``archive_deletes_data``)."""
        return cls.objects.filter(archive_deletes_data=True).exists()
