"""Create, rotate and revoke export links (#411). Callers hold the tournament lock
(``TournamentLockedPostMixin``), so an archived tournament never reaches here.

Every change goes through ``save()`` so the audit log (#400) sees it: ``token`` and
``last_used_at`` are excluded from the log, ``rotated_at`` and ``revoked_at`` are not, so a
rotation or revocation shows up without its secret.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext

from core import site_address
from core.i18n import content
from core.i18n.choice import supported
from core.ical.models import CalendarExportLink, new_token


def active_link(tournament, scope, *, league=None, team=None, referee=None):
    return CalendarExportLink.objects.filter(
        tournament=tournament,
        scope=scope,
        league=league,
        team=team,
        referee=referee,
        revoked_at__isnull=True,
    ).first()


def language_of(link: CalendarExportLink) -> str:
    return supported(link.language) or content.main_language(link.tournament)


def get_or_create_link(tournament, scope, *, league=None, team=None, referee=None, actor=None):
    """The active link for a target, created on first request. ``(link, created)``. A referee's
    own starts in the language of their account; the others are shared, so they start in the
    tournament's main language."""
    found = active_link(tournament, scope, league=league, team=team, referee=referee)
    if found is not None:
        return found, False
    try:
        with transaction.atomic():
            link = CalendarExportLink.objects.create(
                tournament=tournament,
                scope=scope,
                league=league,
                team=team,
                referee=referee,
                language=supported(getattr(actor, "language", "")) if referee else "",
                created_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:  # a concurrent request made it first
        found = active_link(tournament, scope, league=league, team=team, referee=referee)
        if found is None:
            raise
        return found, False
    return link, True


def rotate_link(link: CalendarExportLink) -> CalendarExportLink:
    """A new token on the same row: the old URL stops working at once."""
    link.token = new_token()
    link.rotated_at = now()
    link.save(update_fields=["token", "rotated_at"])
    return link


def revoke_link(link: CalendarExportLink) -> CalendarExportLink:
    link.revoked_at = now()
    link.save(update_fields=["revoked_at"])
    return link


def feed_url(link: CalendarExportLink, request=None) -> str:
    """The absolute feed URL (a secret: show it only to people allowed to hold the link), on
    the same address as the links in mail (``core.site_address``)."""
    return site_address.base_url(request) + reverse("core:ical_feed", args=[link.token])


def webcal_url(url: str) -> str:
    parts = urlsplit(url)
    return url.replace(f"{parts.scheme}://", "webcal://", 1) if parts.scheme else url


ACTIONS = ("create", "language", "rotate", "revoke")


def apply_action(
    action, tournament, scope, *, team=None, referee=None, actor=None, language=""
) -> str | None:
    """Create, rotate or revoke the active link of a team or referee, or change its language.
    Returns the message to show, or ``None`` for an unknown action or language. The caller holds
    the tournament lock."""
    if action not in ACTIONS or (action == "language" and not supported(language)):
        return None
    if action == "create":
        _link, created = get_or_create_link(
            tournament, scope, team=team, referee=referee, actor=actor
        )
        if created:
            return gettext("Calendar link created.")
        return gettext("Your calendar link already exists.")
    link = active_link(tournament, scope, team=team, referee=referee)
    if link is None:
        return gettext("There is no calendar link to change.")
    if action == "language":
        link.language = language
        link.save(update_fields=["language"])
        return gettext("Language saved. Your calendar app shows it the next time it updates.")
    if action == "rotate":
        rotate_link(link)
        return gettext("New calendar link made. The old link no longer works.")
    revoke_link(link)
    return gettext("Calendar link revoked.")
