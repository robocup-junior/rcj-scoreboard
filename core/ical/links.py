"""Create, rotate and revoke export links (#411). Callers hold the tournament lock
(``TournamentLockedPostMixin``), so an archived tournament never reaches here.

Every change goes through ``save()`` so the audit log (#400) sees it: ``token`` and
``last_used_at`` are excluded from the log, ``rotated_at`` and ``revoked_at`` are not, so a
rotation or revocation shows up without its secret.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.timezone import now

from core.ical_models import CalendarExportLink, new_token


def active_link(tournament, scope, *, league=None, team=None, referee=None):
    return CalendarExportLink.objects.filter(
        tournament=tournament,
        scope=scope,
        league=league,
        team=team,
        referee=referee,
        revoked_at__isnull=True,
    ).first()


def get_or_create_link(tournament, scope, *, league=None, team=None, referee=None, actor=None):
    """The active link for a target, created on first request. ``(link, created)``."""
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
    """The absolute feed URL (a secret: show it only to people allowed to hold the link)."""
    path = reverse("core:ical_feed", args=[link.token])
    base = getattr(settings, "PUBLIC_BASE_URL", "")
    if base:
        return base + path
    return request.build_absolute_uri(path) if request is not None else path


def webcal_url(url: str) -> str:
    parts = urlsplit(url)
    return url.replace(f"{parts.scheme}://", "webcal://", 1) if parts.scheme else url


ACTIONS = ("create", "rotate", "revoke")


def apply_action(action, tournament, scope, *, team=None, referee=None, actor=None) -> str | None:
    """Create, rotate or revoke the active link of a team or referee. Returns the message to
    show, or ``None`` for an unknown action. The caller holds the tournament lock."""
    if action not in ACTIONS:
        return None
    if action == "create":
        _link, created = get_or_create_link(
            tournament, scope, team=team, referee=referee, actor=actor
        )
        return "Calendar link created." if created else "Your calendar link already exists."
    link = active_link(tournament, scope, team=team, referee=referee)
    if link is None:
        return "There is no calendar link to change."
    if action == "rotate":
        rotate_link(link)
        return "New calendar link made. The old link no longer works."
    revoke_link(link)
    return "Calendar link revoked."
