"""Mail: rendering and sending helpers, the mail scope mixin, and click/open
tracking. Compose lives in ``core/mail/compose_views.py`` and the template
manager in ``core/mail/template_views.py``. Models live in
``core/mail/models.py`` — see that module's docstring for the
app-boundary/synchronous-send rationale (migration plan Phase 4/5 §E).

Permission tightening (plan Decision D-Mail-6): every mail-admin action
is gated by a ``Cap`` (``mail.send`` / ``mail.templates.manage``), scoped to
*this* tournament — not the source's global CMS-admin flag.

Click/open tracking (``MailClickTrackingView`` / ``MailOpenTrackingView``)
is the one pair of views here that is deliberately public/unauthenticated
— ``tracking_token`` is the entire security boundary, a bearer
capability. Neither view ever raises or
differentiates its response on an unknown token (visibility-safe, same
pattern as ``core.auth_views``'s enumeration-safe login flow).

**Click tracking scope, deliberately narrower than the source**: the
source CMS rewrites every ``<a href>`` in the composed HTML at send time.
That is fragile HTML surgery this port does not attempt. Instead, the
one variable substitution that is itself a link — ``${portal_url}`` — is
wrapped in a per-recipient click-tracking redirect when (and only when)
a template actually references it; the wrapped URL is what is
substituted into the stored ``html_body``/``plain_body``, so clicking it
(from the email or from the plain-text URL) is tracked by construction.
``click_map`` keys are short per-link tokens (NOT the row's
``tracking_token``), one per tracked link — currently at most one entry
("the portal link"). The click-tracking route therefore always carries
an explicit ``<link_key>`` path segment
(``/mail/click/<token>/<link_key>/``) rather than a query param or a
"first entry wins" fallback — simpler to implement correctly than
resolving ambiguity, and it generalises cleanly if a second trackable
link is ever added.
"""

import logging
import re
import secrets
import smtplib
from contextlib import suppress

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import escape
from django.views.generic import View

from core.enquiries.mailboxes import mailbox_of
from core.mail.html_text import html_to_text
from core.mail.models import TEST_MODE_REASON
from core.mixins import CapabilityRequiredMixin
from core.models import League, MailTemplate, OutboundEmail, Team
from core.roles import Cap

logger = logging.getLogger(__name__)

# 1x1 transparent GIF — the standard minimal tracking-pixel byte literal
# (GIF89a, global colour table, transparency extension). No file needed.
_TRACKING_PIXEL_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
    b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x01L\x00;"
)

# Fallback destination for a click-tracking redirect on a garbage/expired
# token or link key — never 404/500, never distinguishes "unknown token"
# from "unknown link" in the response.
_CLICK_FALLBACK_REDIRECT = "/"

_VAR_RE = re.compile(r"\$\{(\w+)\}")


def render_template(text: str, variables: dict, *, html: bool = False) -> str:
    """``${key}`` -> ``variables.get(key, "")``. Deliberately trivial
    string substitution, no templating engine — matches the source's own
    regex-based helper (migration plan §E).

    ``html=True`` escapes each value: team, league and tournament names are
    typed by people other than the sender and must not become markup in the
    ``html_body``. Subjects and plain-text bodies stay unescaped."""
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
    """Synchronous send via ``EmailMultiAlternatives`` (HTML + plain-text
    alternative — an improvement on ``core.auth_views``'s ``send_mail``,
    which is plain-text only; fine for a one-line magic link, not for a
    template-authored HTML email). Wrapped in try/except exactly like
    ``core.auth_views.login_view``'s ``send_mail`` call: catch, log, never
    crash the request — one recipient's SMTP failure must not abort the
    rest of a bulk compose.

    Caller creates the row (status QUEUED) and appends the "queued"
    event before calling this; this function appends exactly one more
    event ("sent" or "error") and advances status to match. An enquiry reply whose
    mailbox is no longer authorized is dropped before delivery.

    ``connection`` lets a bulk send reuse one open backend connection; on a
    send error it is reset so the next message starts on a fresh one. ``headers`` adds
    extra message headers (notification mail sets ``List-Unsubscribe``), on top of the ones
    the row keeps in ``payload["headers"]`` (a reply to an enquiry keeps its Message-ID
    there, so the outbox sends it with the same one).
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
        # ValueError: header-injection guard (see auth_views for the same
        # belt-and-braces note). SMTPException/OSError: backend down, DNS
        # failure, connection refused, etc.
        logger.warning("send_outbound_email failed for %s: %s", outbound_email.to_email, exc)
        # Archiving can delete a volunteer's mail during the SMTP call.
        with suppress(OutboundEmail.NotUpdated):
            outbound_email.record_event("error", status=OutboundEmail.Status.ERROR)
        if connection is not None:
            connection.close()
            _open_connection(connection)
    else:
        _record_sent(outbound_email)


def _open_connection(connection) -> None:
    """Open ``connection`` for reuse; a failure here is left for the next send
    to surface (and record) per message."""
    try:
        connection.open()
    except _SEND_ERRORS as exc:
        logger.warning("Opening mail connection failed: %s", exc)


def _batch_deadlines(teams, tournament, texts) -> dict:
    """``team_deadline_texts`` for ``teams`` when one of ``texts`` uses ``${deadline}``."""
    from documents.deadlines import team_deadline_texts

    if not any("${deadline}" in (t or "") for t in texts):
        return {}
    return team_deadline_texts({t.pk: t for t in teams if t is not None}.values(), tournament)


def _build_variables(team, tournament, open_reviews="", texts=None, deadlines=None) -> dict:
    """Standard variable bag available to every template, independent of
    whether a click-tracked link is used. ``open_reviews`` is the recipient's own
    unfinished-review text ("Remind reviewers"), empty for everyone else. ``texts``: the raw
    template pieces; ``${deadline}`` costs queries, so it is worked out only when one uses it
    (None: always). ``deadlines``: ``team_deadline_texts`` of the whole batch, so a send does not
    look them up team by team."""
    from documents.deadlines import team_deadline_text

    return {
        "team_name": team.name,
        "team_id": str(team.pk),
        "tournament_name": tournament.name,
        "league_name": team.league.name,
        "deadline": (
            (deadlines or {}).get(team.pk) or team_deadline_text(team, tournament)
            if texts is None or any("${deadline}" in (t or "") for t in texts)
            else ""
        ),
        "open_reviews": open_reviews,
    }


def portal_link(team, tracking_token, texts, absolute) -> tuple[str, dict]:
    """If any of ``texts`` (the raw, not-yet-substituted template pieces) references
    ``${portal_url}``, mint a click-tracked redirect URL for the team's portal link and
    return ``(value, click_map)``. Otherwise return ``("", {})``. ``absolute`` makes a path
    absolute (``request.build_absolute_uri`` while composing, ``absolute_url`` from a worker)."""
    if not any("${portal_url}" in (text or "") for text in texts):
        return "", {}
    from documents.portal import portal_url

    raw_url = absolute(portal_url(team))
    link_key = secrets.token_urlsafe(8)
    click_url = absolute(
        reverse("core:mail_click", kwargs={"token": tracking_token, "link_key": link_key})
    )
    return click_url, {link_key: raw_url}


def _append_open_pixel(html_body: str, request, tracking_token: str) -> str:
    pixel_url = request.build_absolute_uri(
        reverse("core:mail_open", kwargs={"token": tracking_token})
    )
    return html_body + f'\n<img src="{pixel_url}" width="1" height="1" alt="" style="display:none">'


def build_composed_email_fields(
    tournament,
    mailing,
    email: str,
    *,
    team,
    reviews: dict,
    deadlines: dict,
    texts: tuple[str, str, str],
    absolute,
    open_pixel_request=None,
    kind: str = "",
) -> dict:
    """Render and assemble ``OutboundEmail`` fields for one recipient of a composed/scheduled
    mailing (either a team contact or a standalone address when ``team is None``)."""
    subject_raw, html_raw, plain_raw = texts
    tracking_token = secrets.token_urlsafe(32)
    open_review_text = reviews.get(email.lower(), "")
    if team is not None:
        variables = _build_variables(team, tournament, open_review_text, texts, deadlines)
        portal_value, click_map = portal_link(team, tracking_token, texts, absolute)
        variables["portal_url"] = portal_value
    else:
        variables = {
            "team_name": "",
            "team_id": "",
            "tournament_name": tournament.name,
            "league_name": "",
            "deadline": "",
            "portal_url": "",
            "open_reviews": open_review_text,
        }
        click_map = {}
    html_body = render_template(html_raw, variables, html=True)
    if open_pixel_request is not None:
        html_body = _append_open_pixel(html_body, open_pixel_request, tracking_token)
    return {
        "tournament": tournament,
        "mailing": mailing,
        "team": team,
        "sport": team.league.league_type if team is not None else "",
        "team_name": team.name if team is not None else "",
        "tracking_token": tracking_token,
        "click_map": click_map,
        "to_email": email,
        "subject": render_template(subject_raw, variables)[:255],
        "html_body": html_body,
        "plain_body": render_template(plain_raw, variables),
        "status": OutboundEmail.Status.QUEUED,
        "kind": kind or mailing.purpose or OutboundEmail.Kind.COMPOSE,
    }


def _template_pool(tournament):
    """Every template usable by ``tournament``: its own rows plus every
    system (``tournament=None``) row."""
    return MailTemplate.objects.filter(Q(tournament=tournament) | Q(tournament__isnull=True))


def template_groups(tournament, *, purposes=None) -> list[dict]:
    """The two groups of the compose picker and the template list (ML-002): the message
    templates the app uses (one per purpose), and the other message templates (the
    tournament's own, then the built-in ones). Each group is
    ``{"key", "label", "templates"}``; empty groups are left out, so a picker never shows a
    heading with nothing under it. ``purposes`` keeps only the saved texts of those purposes."""
    pool = _template_pool(tournament)
    order = {purpose: i for i, purpose in enumerate(MailTemplate.Purpose.values)}
    saved = pool.filter(tournament=tournament).exclude(purpose="")
    if purposes is not None:
        saved = saved.filter(purpose__in=purposes)
    saved = sorted(saved, key=lambda t: order.get(t.purpose, len(order)))
    groups = [
        {"key": "app", "label": "Message templates the app uses", "templates": saved},
        {
            "key": "other",
            "label": "Other message templates",
            "templates": [
                *pool.filter(tournament=tournament, purpose="").select_related("created_by"),
                *pool.filter(tournament__isnull=True),
            ],
        },
    ]
    return [g for g in groups if g["templates"]]


def _report_compose_result(request, *, sent, errors, skipped, unsent) -> None:
    if sent:
        messages.success(request, f"Sent {sent} email(s).")
    if errors:
        messages.error(
            request, f"{errors} email(s) failed to send — see the outgoing messages for details."
        )
    if skipped:
        messages.warning(
            request, f"Skipped {skipped} team(s) with no matching contact email on file."
        )
    if unsent:
        messages.error(
            request,
            f"Stopped after {settings.MAIL_BATCH_SECONDS} s: {unsent} recipient(s) were not emailed. "
            "Check the outgoing messages and send again to the remaining teams.",
        )
    if not (sent or errors or skipped or unsent):
        messages.warning(request, "No recipients selected.")


class _MailScopeMixin(CapabilityRequiredMixin):
    """Mail reaches only the teams of leagues whose sport the caller holds ``mail.send`` in
    (hosts: every team). Compose, the sent log and the email detail all read through
    ``mail_teams`` / ``mail_emails``, so scoping is enforced server-side."""

    required_caps = Cap.MAIL_SEND

    def mail_leagues(self):
        leagues = League.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return leagues
        ids = [lg.pk for lg in leagues if Cap.MAIL_SEND in self.staff.caps(lg)]
        return leagues.filter(pk__in=ids)

    def mail_teams(self):
        return Team.objects.filter(league__in=self.mail_leagues())

    def mail_sports(self) -> list[str]:
        """Sports (``League.Type`` values) in which the caller holds ``mail.send``."""
        return [
            sport for sport in League.Type.values if Cap.MAIL_SEND in self.staff.caps(sport=sport)
        ]

    def mail_emails(self):
        """Keep ordinary recipient grants on sent history; follows grant hosts access only."""
        emails = OutboundEmail.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return emails
        sports = self.mail_sports()
        recipient = Q(pk__in=[])
        for sport in sports:
            recipient |= Q(**{f"payload__recipient_sports__{sport}": True})
        if self.sees_referees():
            recipient |= Q(for_referee=True)
        notification = (
            Q(kind__in=OutboundEmail.NOTIFICATION_KINDS)
            & ~Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM)
            & recipient
        )
        ordinary = ~Q(kind__in=OutboundEmail.NOTIFICATION_KINDS) & Q(sport__in=sports)
        return emails.filter(ordinary | notification)

    def sees_referees(self) -> bool:
        """Referee notifications are read by those who manage soccer referees."""
        from core.roles import Sport

        return self.staff.everything or Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER)

    def detail_emails(self):
        """Use the same recipient boundary for the table, details and row actions."""
        return self.mail_emails()


# ---------------------------------------------------------------------------
# Public: click / open tracking (unauthenticated — tracking_token IS the
# security boundary; never 500s, never distinguishes a garbage token in
# the response).
# ---------------------------------------------------------------------------


class MailClickTrackingView(View):
    def get(self, request, token, link_key, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        target = (outbound.click_map or {}).get(link_key) if outbound else None
        if outbound is None or not target:
            return redirect(_CLICK_FALLBACK_REDIRECT)
        new_status = (
            OutboundEmail.Status.CLICKED
            if outbound.status not in (OutboundEmail.Status.CLICKED, OutboundEmail.Status.ERROR)
            else None
        )
        with suppress(OutboundEmail.NotUpdated):  # archiving deleted the row since the read
            outbound.record_event("clicked", status=new_status)
        return redirect(target)


class MailOpenTrackingView(View):
    def get(self, request, token, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        if outbound is not None:
            new_status = (
                OutboundEmail.Status.OPENED
                if outbound.status == OutboundEmail.Status.SENT
                else None
            )
            with suppress(OutboundEmail.NotUpdated):  # archiving deleted the row since the read
                outbound.record_event("opened", status=new_status)
        return HttpResponse(_TRACKING_PIXEL_GIF, content_type="image/gif")
