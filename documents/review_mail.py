"""Messages around reopening a review: the email to the reviewer when an organizer reopens their
review, and the in-app notice (no email) when a reviewer asks to have it reopened."""

import logging
import smtplib

from django.conf import settings
from django.core.mail import send_mail

from core.models import PendingToast, TournamentMembership, User
from core.people.league_limits import held_in_league
from core.roles import ROLES, Cap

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


def docs_managers(league, cap=Cap.DOCS_CONFIGURE):
    """Active users who set up this league's documents (or, with another ``cap``, what that cap
    covers): the tournament's hosts and holders of a role of the league's sport with ``cap``
    that counts in this league."""
    roles = [
        key for key, role in ROLES.items() if role.sport == league.league_type and cap in role.caps
    ]
    host_ids = TournamentMembership.objects.filter(
        tournament=league.tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    grant_ids = held_in_league(league, role__permission__in=roles).values_list(
        "person__user_id", flat=True
    )
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *grant_ids])


def notify_reopen_request(review, team, config) -> None:
    """Toast every organizer of the league's documents that the reviewer asks to reopen their
    review; once per organizer while an identical notice is still undelivered."""
    text = f"{review.reviewer.email} asks to reopen their review of {team.name} ({config.name})."
    managers = docs_managers(config.league)
    waiting = set(
        PendingToast.objects.filter(
            recipient__in=managers, text=text, delivered_at__isnull=True
        ).values_list("recipient_id", flat=True)
    )
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=PendingToast.Level.INFO, text=text)
        for user in managers
        if user.pk not in waiting
    )
