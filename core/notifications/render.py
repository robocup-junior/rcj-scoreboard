"""Render one queued notification (an ``OutboundEmail``) into its tracked body.

The payload says what to write (``heading``, ``lines``, an optional ``link_path`` and
``manage_path``); this module owns the wording around it. Autoescape is on for the HTML,
and a payload line is data, never markup.

Tracking: a notification records that it was sent, and, where the
mail client lets us know, that it was opened and its link clicked. It uses the same open
pixel and click redirect as composed mail. The footer says so, and ``docs/data-protection.md``
lists it. "Opened" is approximate: some clients preload images, others block them.
"""

import secrets
from dataclasses import dataclass

from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse

from core import site_address
from core.models import OutboundEmail


class BaseUrlMissing(Exception):
    """``PUBLIC_BASE_URL`` is not set: links in mail cannot be built."""


def base_url() -> str:
    """The site's public address. In test mode without ``PUBLIC_BASE_URL``, the address its
    pages are served on; the localhost fallback only before the first page."""
    if settings.PUBLIC_BASE_URL:
        return settings.PUBLIC_BASE_URL
    if settings.MAIL_TEST_MODE:
        return site_address.served() or settings.MAIL_TEST_BASE_URL
    raise BaseUrlMissing("PUBLIC_BASE_URL is not set")


def absolute_url(path: str) -> str:
    return f"{base_url()}/{path.lstrip('/')}"


@dataclass
class Rendered:
    plain: str
    html: str
    click_map: dict
    headers: dict


def render_delivery(delivery: OutboundEmail) -> Rendered:
    """Bodies, tracking links and mail headers for ``delivery``."""
    token = delivery.tracking_token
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
        "lines": delivery.lines,
        # The parts of a schedule change carry the changed values, which only the HTML shows.
        "entries": payload.get("parts") or [{"line": line} for line in delivery.lines],
        "link_url": link_url,
        "link_label": payload.get("link_label") or "Open the schedule",
        "manage_url": manage_url,
        "follow_stops": [
            {"team": stop["team"], "url": absolute_url(stop["path"])}
            for stop in payload.get("follow_stops", [])
        ],
        "why": payload.get("why") or "an organizer added your address to the schedule emails",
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
        plain=render_to_string("notifications/email/message.txt", ctx),
        html=render_to_string("notifications/email/message.html", ctx),
        click_map=click_map,
        headers=headers,
    )


def apply_rendered(mail: OutboundEmail, rendered: Rendered) -> None:
    """Write the rendered bodies and tracking links onto the queued row."""
    mail.html_body = rendered.html
    mail.plain_body = rendered.plain
    mail.click_map = rendered.click_map
    mail.save(update_fields=["html_body", "plain_body", "click_map"])
