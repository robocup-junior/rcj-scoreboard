"""Render one ``NotificationDelivery`` into a tracked ``OutboundEmail`` body.

The payload says what to write (``heading``, ``lines``, an optional ``link_path`` and
``manage_path``); this module owns the wording around it. Autoescape is on for the HTML,
and a payload line is data, never markup.

Tracking (decided 2026-10-29, #184): a notification records that it was sent, and, where the
mail client lets us know, that it was opened and its link clicked. It uses the same open
pixel and click redirect as composed mail. The footer says so, and ``docs/data-protection.md``
lists it. "Opened" is approximate: some clients preload images, others block them.
"""

import secrets
from dataclasses import dataclass, field

from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse

from core.models import NotificationDelivery, OutboundEmail


class BaseUrlMissing(Exception):
    """``PUBLIC_BASE_URL`` is not set: links in mail cannot be built."""


def absolute_url(path: str) -> str:
    if not settings.PUBLIC_BASE_URL:
        raise BaseUrlMissing("PUBLIC_BASE_URL is not set")
    return f"{settings.PUBLIC_BASE_URL}/{path.lstrip('/')}"


@dataclass
class Rendered:
    subject: str
    plain: str
    html: str
    tracking_token: str
    click_map: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)


def render_delivery(delivery: NotificationDelivery, tracking_token: str | None = None) -> Rendered:
    """Subject, bodies, tracking links and mail headers for ``delivery``."""
    token = tracking_token or secrets.token_urlsafe(32)
    payload = delivery.payload or {}
    click_map: dict = {}
    link_url = ""
    if payload.get("link_path"):
        link_key = secrets.token_urlsafe(8)
        click_map[link_key] = absolute_url(payload["link_path"])
        link_url = absolute_url(reverse("core:mail_click", args=[token, link_key]))
    manage_url = absolute_url(payload["manage_path"]) if payload.get("manage_path") else ""
    ctx = {
        "delivery": delivery,
        "tournament": delivery.tournament,
        "heading": payload.get("heading") or delivery.subject,
        "lines": payload.get("lines") or [],
        "link_url": link_url,
        "link_label": payload.get("link_label") or "Open the schedule",
        "manage_url": manage_url,
        "why": payload.get("why") or "your address was signed up for schedule emails",
        "pixel_url": absolute_url(reverse("core:mail_open", args=[token])),
    }
    headers = {}
    if manage_url:
        headers["List-Unsubscribe"] = f"<{manage_url}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    reply_to = getattr(getattr(delivery.tournament, "notification_settings", None), "reply_to", "")
    if reply_to:
        headers["Reply-To"] = reply_to
    return Rendered(
        subject=delivery.subject,
        plain=render_to_string("notifications/email/message.txt", ctx),
        html=render_to_string("notifications/email/message.html", ctx),
        tracking_token=token,
        click_map=click_map,
        headers=headers,
    )


def create_outbound(delivery: NotificationDelivery, rendered: Rendered) -> OutboundEmail:
    teams = list(delivery.teams.all()[:2])
    outbound = OutboundEmail.objects.create(
        tournament=delivery.tournament,
        kind=OutboundEmail.Kind.NOTIFICATION,
        team=teams[0] if len(teams) == 1 else None,
        tracking_token=rendered.tracking_token,
        to_email=delivery.email,
        subject=rendered.subject,
        html_body=rendered.html,
        plain_body=rendered.plain,
        status=OutboundEmail.Status.QUEUED,
        click_map=rendered.click_map,
    )
    outbound.record_event("queued")
    return outbound
