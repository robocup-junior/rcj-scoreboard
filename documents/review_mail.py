"""The email to the reviewer when an organizer reopens their review."""

import logging
import smtplib

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def send_reopened(request, review, team, config, review_url) -> bool:
    """Tell the reviewer their review of ``team`` was reopened. A mail failure is logged, never
    raised (the reopen stands); returns whether the message went out. Test mode
    (``MAIL_TEST_MODE``) sends nothing, like every other outgoing mail."""
    if settings.MAIL_TEST_MODE:
        logger.info("Test mode: no reopen mail to %s", review.reviewer.email)
        return False
    link = request.build_absolute_uri(review_url)
    try:
        send_mail(
            subject=f"Your review of {team.name} was reopened",
            message=(
                f"Your review of {team.name} ({config.name}) was reopened. "
                f"You can change it and submit again.\n\n{link}\n"
            ),
            from_email=None,
            recipient_list=[review.reviewer.email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        logger.warning("send_mail failed for a reopened review: %s", exc)
        return False
    return True
