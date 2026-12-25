"""Sending composed mail: filling in a text, turning a mailing into one e-mail per recipient, and
handing an e-mail to the mail server.

The link ``${portal_url}`` goes through a click-tracking redirect of the e-mail's own
(``core.mail.views.MailClickTrackingView``); other links in a text are left as they are.
"""

import logging
import re
import secrets
import smtplib
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils.html import escape

from core.enquiries.mailboxes import mailbox_of
from core.mail.html_text import html_to_text
from core.mail.models import (
    TEST_MODE_REASON,
    Mailing,
    OutboundEmail,
    fit_key,
    new_tracking_token,
)
from core.mail.recipients import open_reviews
from core.models import Team

logger = logging.getLogger(__name__)

_VAR_RE = re.compile(r"\$\{(\w+)\}")


def render_template(text: str, variables: dict, *, html: bool = False) -> str:
    """``text`` with each ``${key}`` replaced by its value, blank when ``variables`` lacks it.
    ``html=True`` escapes the values: team, league and tournament names are typed by people
    other than the sender and must not become markup."""
    if not text:
        return ""
    if html:
        return _VAR_RE.sub(lambda m: escape(str(variables.get(m.group(1), ""))), text)
    return _VAR_RE.sub(lambda m: str(variables.get(m.group(1), "")), text)


_SEND_ERRORS = (ValueError, smtplib.SMTPException, OSError)


def _record_sent(row: OutboundEmail) -> None:
    if row.kind == OutboundEmail.Kind.ENQUIRY:
        from core.enquiries.service import record_sent_reply

        record_sent_reply(row)
    else:
        # Archiving may have deleted the volunteer's mail during the SMTP call; status is SENT.
        with suppress(OutboundEmail.NotUpdated):
            row.record_event("sent", status=OutboundEmail.Status.SENT)


def send_outbound_email(
    outbound_email: OutboundEmail, connection=None, *, headers: dict | None = None
) -> None:
    """Send a queued row now (HTML with a plain-text part) and record how it went: one event,
    "sent" or "error", and the status with it. It never raises for a failed send, so one bad
    address does not stop a batch. An enquiry reply whose mailbox is no longer authorized is
    dropped instead.

    ``connection`` lets a batch reuse one open connection; after an error it is reset, so the next
    message starts on a fresh one. ``headers`` are added to the ones the row keeps in
    ``payload["headers"]`` (a reply to an enquiry keeps its Message-ID there, so every send of
    the row has the same one).
    """
    kept = (outbound_email.payload or {}).get("headers") or {}
    if outbound_email.kind == OutboundEmail.Kind.ENQUIRY and kept.get("Reply-To"):
        mailbox = mailbox_of(outbound_email.tournament)
        if mailbox is None or mailbox.address != kept["Reply-To"]:
            outbound_email.reason = "The enquiry mailbox is no longer available."
            outbound_email.status = OutboundEmail.Status.DROPPED
            with suppress(OutboundEmail.NotUpdated):  # archiving deleted it since the claim
                outbound_email.save(update_fields=["reason", "status"])
            return
    if settings.MAIL_TEST_MODE:
        # Test mode: nothing is delivered. The row ends as sent, with the reason in words.
        outbound_email.reason = TEST_MODE_REASON
        try:
            outbound_email.save(update_fields=["reason"])
        except OutboundEmail.NotUpdated:
            outbound_email.status = OutboundEmail.Status.DROPPED  # archiving deleted the row
            return
        _record_sent(outbound_email)
        return
    if kept:
        headers = {**kept, **(headers or {})}
    # Every outgoing HTML mail carries a text part: derive one when the row has none.
    plain_body = outbound_email.plain_body or html_to_text(outbound_email.html_body)
    message = EmailMultiAlternatives(
        subject=outbound_email.subject,
        body=plain_body,
        to=[outbound_email.to_email],
        connection=connection,
        headers=headers,
    )
    message.attach_alternative(outbound_email.html_body, "text/html")
    try:
        message.send(fail_silently=False)
    except _SEND_ERRORS as exc:
        # ValueError: Django's guard against a header injected through the subject or address.
        logger.warning("send_outbound_email failed for %s: %s", outbound_email.to_email, exc)
        # Archiving can delete a volunteer's mail during the SMTP call.
        with suppress(OutboundEmail.NotUpdated):
            outbound_email.record_event("error", status=OutboundEmail.Status.ERROR)
        if connection is not None:
            connection.close()
            open_connection(connection)
    else:
        _record_sent(outbound_email)


def open_connection(connection) -> None:
    """Open ``connection`` for reuse; a failure here is left for the next send
    to surface (and record) per message."""
    try:
        connection.open()
    except _SEND_ERRORS as exc:
        logger.warning("Opening mail connection failed: %s", exc)


def team_variables(teams, tournament, texts) -> dict[int, dict]:
    """``{team pk: {name: value}}``: what the ``texts`` of a message may say about each team.
    ``${deadline}`` costs queries (the same few for any number of teams), so it is only worked out
    when a text uses it."""
    from documents.deadlines import team_deadline_texts

    teams = list(teams)
    deadlines = team_deadline_texts(teams, tournament) if _uses("deadline", texts) else {}
    return {
        team.pk: {
            "team_name": team.name,
            "team_id": str(team.pk),
            "tournament_name": tournament.name,
            "league_name": team.league.name,
            "deadline": deadlines.get(team.pk, ""),
        }
        for team in teams
    }


def _uses(name: str, texts) -> bool:
    return any(f"${{{name}}}" in (text or "") for text in texts)


def queue_mailing(
    mailing: Mailing, recipients: Iterable[dict], absolute_url: Callable[[str], str], *, due=None
) -> Iterator[OutboundEmail]:
    """The e-mails of ``mailing``, each saved as it is yielded: one per ``{"email", "team_id"}``
    of ``recipients``, a repeated one once. ``absolute_url`` makes a path a full link.

    ``due``: when the notifier may send them; a row that is there already is not made again.
    ``None``: the caller sends each row itself, so the notifier leaves them alone, and they
    carry an open-tracking pixel.

    A stored address that is no longer a contact of its team still gets ordinary mail, but no
    message with the team's portal link."""
    tournament = mailing.tournament
    texts = (mailing.subject, mailing.html_body, mailing.plain_body)
    recipients = list(recipients)
    teams = (
        Team.objects.select_related("league")
        .prefetch_related("contacts")
        .in_bulk({r["team_id"] for r in recipients if r.get("team_id")})
    )
    variables = team_variables(teams.values(), tournament, texts)
    reviews = open_reviews(mailing.recipient_rule, tournament)
    portal = _uses("portal_url", texts)
    seen = set()
    for recipient in recipients:
        email, team = (recipient.get("email") or "").strip(), teams.get(recipient.get("team_id"))
        address = email.lower()
        key = (recipient.get("team_id") or 0, address)
        if not email or key in seen:
            continue
        seen.add(key)
        if (
            portal
            and team is not None
            and address not in {contact.email.lower() for contact in team.contacts.all()}
        ):
            continue
        dedupe_key = fit_key(f"mailing:{mailing.pk}:{key[0]}:{address}") if due else None
        if due and OutboundEmail.objects.filter(dedupe_key=dedupe_key).exists():
            continue
        token = new_tracking_token()
        values = {
            "tournament_name": tournament.name,
            **(variables[team.pk] if team is not None else {}),
            "open_reviews": reviews.get(address, ""),
        }
        click_map = {}
        if portal and team is not None:
            values["portal_url"], click_map = _portal_link(team, token, absolute_url)
        html_body = render_template(mailing.html_body, values, html=True)
        if due is None:
            pixel = absolute_url(reverse("core:mail_open", kwargs={"token": token}))
            html_body += f'\n<img src="{pixel}" width="1" height="1" alt="" style="display:none">'
        row = OutboundEmail.objects.create(
            tournament=tournament,
            mailing=mailing,
            kind=mailing.purpose or OutboundEmail.Kind.COMPOSE,
            team=team,
            tracking_token=token,
            click_map=click_map,
            to_email=email,
            subject=render_template(mailing.subject, values),
            html_body=html_body,
            plain_body=render_template(mailing.plain_body, values),
            send_after=due,
            dedupe_key=dedupe_key,
        )
        row.record_event("queued")
        yield row


def _portal_link(team, tracking_token: str, absolute_url) -> tuple[str, dict]:
    """A tracked link to ``team``'s portal, and the click map that says where it leads."""
    from documents.portal import portal_url

    link_key = secrets.token_urlsafe(8)
    click_url = reverse("core:mail_click", kwargs={"token": tracking_token, "link_key": link_key})
    return absolute_url(click_url), {link_key: absolute_url(portal_url(team))}
