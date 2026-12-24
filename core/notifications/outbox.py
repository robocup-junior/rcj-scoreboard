"""Drain the notification outbox: claim due rows, send them, record the result.

The outbox is ``OutboundEmail`` itself: a notification is a row of a notification ``kind``
that is queued without a body and rendered here, at send time. Rows of every other kind
(composed mail) are queued with their finished body and are only sent here, when
``send_after`` has passed. Scheduled ``Mailing`` rows are expanded into such rows at their
``send_at`` (``expand_due_mailings``), at the start of the pass.

``drain`` is one idempotent pass. Rows are claimed under ``select_for_update(skip_locked=True)``
(where the database supports it) and flipped to ``sending`` before any SMTP call, so two
passes running at once never send the same row. A crash between the SMTP send and the status
update leaves a ``sending`` row that is re-queued after ``CLAIM_TTL``: at-least-once delivery,
so one message can rarely arrive twice.

Limits, all rolling windows read from the log itself so they hold however often a pass runs:
``NOTIFY_SEND_PER_MINUTE`` and ``NOTIFY_EMAILS_PER_HOUR`` (reminders and changes only; see
settings). Retries wait 2, 10 and 30 minutes, then the row ends as ``error``.
"""

import datetime
import logging
import secrets
import time
from copy import deepcopy
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.conf import settings
from django.core.mail import get_connection
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core import sending_switch
from core.activity.audit import log_change, updated_changes
from core.mail.models import TEST_MODE_REASON, Mailing
from core.mail.views import (
    _batch_deadlines,
    _build_variables,
    portal_link,
    render_template,
    send_outbound_email,
)
from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    Team,
    Tournament,
    tournament_tz,
)
from core.notifications.archive_prompt import prompt_due
from core.notifications.audience import FollowerPrefs, audience
from core.notifications.items import all_items
from core.notifications.models import base_url_missing_in_production
from core.notifications.render import BaseUrlMissing, absolute_url, apply_rendered, render_delivery

logger = logging.getLogger(__name__)

CLAIM_TTL = datetime.timedelta(minutes=10)
RETRY_DELAYS = (
    datetime.timedelta(minutes=2),
    datetime.timedelta(minutes=10),
    datetime.timedelta(minutes=30),
)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
#: How long one build of a tournament's audience and items serves a pass, in seconds. Mail that
#: goes out slowly must not use an opt-out or a schedule much older than this.
READS_MAX_AGE = 30

Status = OutboundEmail.Status
Kind = OutboundEmail.Kind


@dataclass
class DrainResult:
    sent: int = 0
    failed: int = 0
    retried: int = 0
    dropped: int = 0
    requeued_stale: int = 0
    #: Mailings whose expansion failed this pass (logged; they stay scheduled for the next one).
    unexpanded: list[int] = field(default_factory=list)
    #: Why the pass stopped early, for the heartbeat: "", ``SENDING_OFF``, "no PUBLIC_BASE_URL",
    #: "hourly fuse".
    blocked: str = ""
    #: Dry run only: ids that would be attempted.
    would_send: list[int] = field(default_factory=list)
    would_send_new: int = 0


def _retry_delay(attempts: int) -> datetime.timedelta:
    return RETRY_DELAYS[min(max(attempts, 1), len(RETRY_DELAYS)) - 1]


def _outbox():
    """Every row the pass may send: notifications, and composed mail that was queued."""
    return OutboundEmail.objects.all()


def _is_notification(delivery: OutboundEmail) -> bool:
    return delivery.kind in OutboundEmail.NOTIFICATION_KINDS


def _requeue_stale(now) -> int:
    def stale():
        return OutboundEmail.objects.filter(
            status=Status.SENDING,
            claimed_at__lt=now - CLAIM_TTL,
        )

    # A row that keeps killing the process must end too, like any other failing row.
    OutboundEmail.objects.filter(pk__in=stale().filter(attempts__gte=MAX_ATTEMPTS)).update(
        status=Status.ERROR, reason=f"Did not finish {MAX_ATTEMPTS} times; giving up."
    )
    return OutboundEmail.objects.filter(pk__in=stale()).update(
        status=Status.QUEUED, reason="Earlier attempt did not finish; trying again."
    )


def _claim(
    now, *, dry_run: bool, planned=(), limit: int | None = None
) -> tuple[list[OutboundEmail], str]:
    # ``sent_at`` is only set once a mail went out, whatever happened to it afterwards
    # (opened, clicked), so the windows count those too.
    minute_left = (
        settings.NOTIFY_SEND_PER_MINUTE
        - _outbox().filter(sent_at__gt=now - datetime.timedelta(minutes=1)).count()
    )
    fuse_left = (
        settings.NOTIFY_EMAILS_PER_HOUR
        - _outbox()
        .filter(
            kind__in=OutboundEmail.FUSED_KINDS,
            sent_at__gt=now - datetime.timedelta(hours=1),
        )
        .count()
    )
    blocked = ""
    if fuse_left <= 0:
        blocked = "hourly fuse"
    if limit is not None:
        minute_left = min(minute_left, limit)
    if minute_left <= 0:
        return [], blocked
    with transaction.atomic():
        due = (
            _outbox()
            .select_for_update(skip_locked=True)
            .filter(status=Status.QUEUED, send_after__lte=now)
            .order_by("send_after", "id")
        )
        if dry_run:
            due = (
                _outbox()
                .filter(
                    Q(status=Status.QUEUED)
                    | Q(
                        status=Status.SENDING,
                        claimed_at__lt=now - CLAIM_TTL,
                        attempts__lt=MAX_ATTEMPTS,
                    ),
                    send_after__lte=now,
                )
                .order_by("send_after", "id")
            )
        if fuse_left <= 0:  # spent: fused rows must not crowd out welcome/confirm mail
            due = due.exclude(kind__in=OutboundEmail.FUSED_KINDS)
        claimed: list[OutboundEmail] = []
        candidates = due[: minute_left + 50]
        if dry_run:
            candidates = sorted(
                [
                    *candidates,
                    *(
                        d
                        for d in planned
                        if fuse_left > 0 or d.kind not in OutboundEmail.FUSED_KINDS
                    ),
                ],
                key=lambda d: (d.send_after, d.pk is None, d.pk or 0),
            )[: minute_left + 50]
        for delivery in candidates:
            if len(claimed) >= minute_left:
                break
            if delivery.kind in OutboundEmail.FUSED_KINDS:
                if fuse_left <= 0:
                    blocked = "hourly fuse"
                    continue
                fuse_left -= 1
            claimed.append(delivery)
        if claimed and not dry_run:
            OutboundEmail.objects.filter(pk__in=[d.pk for d in claimed]).update(
                status=Status.SENDING, claimed_at=now, attempts=F("attempts") + 1
            )
            for delivery in claimed:
                delivery.attempts += 1
    return claimed, blocked


class TournamentReads:
    """The audience and the schedule items of each tournament in one pass, built once for all
    its messages and again after ``READS_MAX_AGE``."""

    def __init__(self):
        self._built = {}

    def _get(self, key, build):
        built_at, value = self._built.get(key, (None, None))
        if built_at is None or time.monotonic() - built_at > READS_MAX_AGE:
            value = build()
            self._built[key] = (time.monotonic(), value)
        return value

    def recipients(self, tournament, conf) -> dict:
        return self._get(("audience", tournament.pk), lambda: audience(tournament, conf=conf))

    def items(self, tournament) -> dict:
        """``{key: Item}``; people who share an item share its key, and the first one stands."""
        return self._get(
            ("items", tournament.pk),
            lambda: {item.key: item for item in reversed(all_items(tournament))},
        )


def _drop_reason(delivery: OutboundEmail, now, reads: TournamentReads, *, conf=None) -> str:
    """Check fresh delivery state, or an explicit read-only preview configuration."""
    tournament = (
        conf.tournament if conf is not None else Tournament.objects.get(pk=delivery.tournament_id)
    )
    if tournament.is_archived:
        return "Tournament archived."
    if delivery.kind == Kind.ARCHIVE_PROMPT:
        if not tournament.memberships.filter(
            user__is_active=True, user__email=delivery.to_email, role="host"
        ).exists():
            return "The recipient no longer hosts this tournament."
        # A queued prompt still fits if the next pass lands on the revised day 30.
        if tournament.end_date.isoformat() != delivery.payload["end_date"] and not prompt_due(
            tournament, now
        ):
            return "The tournament end date changed."
        return ""
    if not _is_notification(delivery) or delivery.kind == Kind.REVIEW_DIGEST:
        # Composed mail follows the host's send, the review digest the reviewer's role: neither
        # follows the schedule notification switches or opt-ins.
        return ""
    if conf is None:
        conf = NotificationSettings.objects.filter(tournament=tournament).first()
    if conf is None or not conf.enabled:
        return "Notifications are switched off for this tournament."
    if delivery.kind == Kind.FOLLOW_CONFIRM and not conf.public_follow_enabled:
        return "Following teams is switched off for this tournament."
    expires = (delivery.payload or {}).get("expires_at")
    if expires and (when := parse_datetime(expires)) and when <= now:
        return "Too late: the item has already started."
    if delivery.kind in (Kind.WELCOME, Kind.REMINDER, Kind.CHANGE):
        recipient = reads.recipients(tournament, conf).get(
            (delivery.to_email or "").strip().lower()
        )
        if recipient is None:
            return "The recipient has opted out or no longer has a notification role."
        if delivery.kind == Kind.WELCOME:
            if not isinstance(recipient.optin, NotificationOptIn) or not (
                recipient.team_ids or recipient.referee_ids or recipient.extra_scopes
            ):
                return "The recipient no longer has a personal notification role."
        else:
            item = None
            if delivery.item_key and (
                delivery.kind == Kind.REMINDER or "item_fp" in delivery.payload
            ):
                item = reads.items(tournament).get(delivery.item_key)
                if item is None or item.cancelled or item.finished:
                    return "The reminder's item is no longer on the schedule."
                expiry = parse_datetime((delivery.payload or {}).get("expires_at", ""))
                if item.start is None or (expiry is not None and item.start != expiry):
                    return "The reminder's start time has changed."
                if "item_fp" in delivery.payload and delivery.payload["item_fp"] != item.fp:
                    _refresh_waiting_reminder(delivery, item, tournament)
            if not _keep_current_content(delivery, conf, recipient, item):
                return (
                    "The message types are switched off or their notification roles were removed."
                )
    return ""


def _refresh_waiting_reminder(delivery, item, tournament):
    """Update an unsent same-start reminder instead of losing its consumed reminder point."""
    from core.notifications.planner import CHANGED_SINCE, _describe_change, _has_news, fmt_when

    payload = dict(delivery.payload)
    tz = tournament_tz(tournament)
    scope = list(item.scope)
    parts = []
    if Kind.REMINDER in delivery.types:
        place = f", {item.fp['field']}" if item.fp.get("field") else ""
        parts.append(
            {
                "type": Kind.REMINDER,
                "scope": scope,
                "line": f"{item.title}, {fmt_when(item.start, tz)}{place}.",
            }
        )
        delivery.subject = f"Reminder: {item.title} at {fmt_when(item.start, tz)}"[:255]
        payload["heading"] = f"Coming up at {fmt_when(item.start, tz)}"
    state = NotifiedItemState(
        title=item.title,
        item_key=item.key,
        notified_fp=payload["change_from"] if "change_from" in payload else payload["item_fp"],
        current_fp={**item.fp, "_scope": scope},
    )
    # A change taken back while the reminder waited is no longer said.
    if Kind.CHANGE in delivery.types and _has_news(state, tz):
        line, change = _describe_change(state, tz)
        if Kind.REMINDER in delivery.types:  # as the planner wrote it
            line = f"{CHANGED_SINCE}: {line}"
            change = change and {**change, "lead": CHANGED_SINCE}
        part = {"type": Kind.CHANGE, "scope": scope, "line": line}
        if change:
            part["change"] = change
        parts.append(part)
    payload["parts"] = parts
    payload["item_fp"] = item.fp
    delivery.payload = payload


def _scope_is_current(recipient, scope) -> bool:
    if scope is None:
        # Legacy ordinary rows did not record scopes. Never guess a follower's team.
        return not isinstance(recipient.optin, FollowerPrefs)
    kind, pk = scope
    return (
        (kind, pk) in recipient.extra_scopes
        or (kind == "team" and pk in recipient.all_team_ids)
        or (kind == "referee" and pk in recipient.referee_ids)
    )


def _keep_current_content(delivery, conf, recipient, item) -> bool:
    """Retain only content still enabled and covered by the recipient's current roles."""
    allowed = set()
    if conf.reminders_enabled and recipient.optin.reminders:
        allowed.add(Kind.REMINDER)
    if conf.changes_enabled and recipient.optin.changes:
        allowed.add(Kind.CHANGE)
    payload = dict(delivery.payload or {})
    parts = payload.get("parts")
    if parts is None:
        # Earlier combined rows stored the reminder first, followed by change text.
        parts = []
        lines = payload.get("lines", [])
        scopes = payload.get("scopes", [])
        for index, line in enumerate(lines):
            kind = (
                Kind.CHANGE
                if delivery.kind == Kind.REMINDER and index and Kind.CHANGE in delivery.types
                else delivery.kind
            )
            scope = (
                item.scope if item is not None else (scopes[index] if index < len(scopes) else None)
            )
            parts.append({"type": kind, "line": line, "scope": scope})
    kept = [p for p in parts if p["type"] in allowed and _scope_is_current(recipient, p["scope"])]
    if not kept:
        return False
    delivery.types = [
        kind for kind in (Kind.REMINDER, Kind.CHANGE) if any(p["type"] == kind for p in kept)
    ]
    delivery.kind = delivery.types[0]
    payload["parts"] = kept
    payload["lines"] = [p["line"] for p in kept]
    payload["scopes"] = [p["scope"] for p in kept if p["scope"] is not None]
    if delivery.kind == Kind.CHANGE:
        delivery.subject = (
            "Schedule change" + ("s" if len(kept) > 1 else "") + f" for {delivery.tournament.name}"
        )
        payload["heading"] = "Your schedule changed"
    team_ids = sorted({p["scope"][1] for p in kept if p["scope"] and p["scope"][0] == "team"})
    teams = {t.pk: t for t in Team.objects.filter(pk__in=team_ids).select_related("league")}
    if team_ids and (team := teams.get(team_ids[0])) is not None:
        payload["link_path"] = reverse(
            "tournament:team_schedule",
            kwargs={
                "slug": delivery.tournament.slug,
                "abbrev": team.league.abbrev,
                "team_pk": team.pk,
            },
        )
    payload["manage_path"] = recipient.manage_path
    if isinstance(recipient.optin, FollowerPrefs):
        stops = [
            {"team": teams[tid].name, "path": f"/notify/follow/{recipient.follow_tokens[tid]}/"}
            for tid in team_ids
            if tid in recipient.follow_tokens and tid in teams
        ]
        if not stops:
            return False
        payload["recipient_sports"] = {}
        delivery.for_referee = False
        payload["why"] = "you follow a team"
        payload["follow_stops"], payload["manage_path"] = stops, stops[0]["path"]
    else:
        payload.pop("follow_stops", None)
        if payload.get("why") == "you follow a team":
            payload["why"] = "your address is opted in to schedule emails"
    delivery.payload = payload
    return True


def _finish(mail, *, only=(Status.SENDING,), **fields) -> None:
    """Write the outcome, only while the row is still in ``only`` (claimed by this pass)."""
    OutboundEmail.objects.filter(pk=mail.pk, status__in=only).update(**fields)


def _send_one(
    mail: OutboundEmail, connection, now, result: DrainResult, reads: TournamentReads
) -> None:
    if reason := _drop_reason(mail, now, reads):
        fields = {"status": Status.DROPPED, "reason": reason}
        with transaction.atomic():
            if (
                mail.kind == Kind.REMINDER
                and mail.sent_at is None
                and mail.payload.get("expires_at")
                and reason
                in (
                    "The reminder's start time has changed.",
                    "The reminder's item is no longer on the schedule.",
                )
            ):
                # Queuing consumes reminder points. A discarded, unsent item or start
                # must be eligible if restored, without resetting a newer start's points.
                NotifiedItemState.objects.filter(
                    tournament_id=mail.tournament_id,
                    email__iexact=mail.to_email,
                    item_key=mail.item_key,
                    reminded_points__start=mail.payload["expires_at"],
                ).update(reminded_for=None, reminded_points={})
                fields["dedupe_key"] = None
            if mail.kind == Kind.ARCHIVE_PROMPT and mail.sent_at is None:
                # A changed end date or host can make a new prompt due later.
                fields["dedupe_key"] = None
            _finish(mail, **fields)
        result.dropped += 1
        return
    headers = None
    if _is_notification(mail):
        _finish(
            mail,
            kind=mail.kind,
            types=mail.types,
            subject=mail.subject,
            payload=mail.payload,
            for_referee=mail.for_referee,
        )
        try:
            rendered = render_delivery(mail, tracking_token=mail.tracking_token)
        except BaseUrlMissing:
            _finish(mail, status=Status.QUEUED, reason="PUBLIC_BASE_URL is not set.")
            result.blocked = "no PUBLIC_BASE_URL"
            return
        apply_rendered(mail, rendered)
        headers = rendered.headers
    # The row stays "sending" (claimed) through the SMTP call; the send moves it to sent or error.
    try:
        mail.record_event("retry" if mail.events else "queued")
    except OutboundEmail.NotUpdated:
        result.dropped += 1  # archiving deleted the claimed row (#692)
        return
    send_outbound_email(mail, connection=connection, headers=headers)
    settled = (Status.SENT, Status.ERROR)
    if mail.status == Status.DROPPED:
        result.dropped += 1
    elif mail.status != Status.ERROR:
        _finish(
            mail,
            only=settled,
            sent_at=mail.sent_at if mail.kind == Kind.ENQUIRY else timezone.now(),
            reason=TEST_MODE_REASON if settings.MAIL_TEST_MODE else "",
        )
        result.sent += 1
    elif mail.attempts < MAX_ATTEMPTS:
        from core.notifications.planner import fmt_when

        again = now + _retry_delay(mail.attempts)
        _finish(
            mail,
            only=settled,
            status=Status.QUEUED,
            send_after=again,
            reason=f"Sending failed (attempt {mail.attempts}); trying again at "
            f"{fmt_when(again, tournament_tz(mail.tournament))}.",
        )
        result.retried += 1
    else:
        _finish(
            mail,
            only=settled,
            reason=f"Sending failed {mail.attempts} times; giving up.",
        )
        result.failed += 1


def _recipients_of(mailing: Mailing, now):
    """``[{"email", "team_id"}]`` for the Mailing, or ``None`` when they cannot be worked out
    yet (a rule, before ``core.mail.recipients.evaluate`` exists)."""
    if mailing.fixed:
        return list(mailing.fixed_recipients or [])
    try:
        from core.mail.recipients import evaluate
    except ImportError:
        return None
    return list(
        evaluate(mailing.recipient_rule, tournament=mailing.tournament, now=mailing.send_at or now)
    )


def _expand(mailing: Mailing, now) -> int | None:
    """Turn one scheduled Mailing into queued rows. ``None``: left scheduled, not expanded."""
    from core.models import Team
    from core.notifications.planner import fit_key

    with transaction.atomic():
        # The conditional update is the claim: of two passes (or a pass and "Don't send")
        # exactly one changes the status, the other sees 0 rows and does nothing.
        if not Mailing.objects.filter(pk=mailing.pk, status=Mailing.Status.SCHEDULED).update(
            status=Mailing.Status.SENDING, updated_at=timezone.now()
        ):
            return None
        recipients = _recipients_of(mailing, now)
        if recipients is None:
            transaction.set_rollback(True)  # undo the claim: it stays scheduled
            return None
        teams = {
            t.pk: t
            for t in Team.objects.filter(
                pk__in={r["team_id"] for r in recipients if r.get("team_id")}
            ).select_related("league")
        }
        created = 0
        seen = set()
        uses_portal = any(
            "${portal_url}" in (text or "")
            for text in (mailing.subject, mailing.html_body, mailing.plain_body)
        )
        from core.mail.recipients import open_reviews

        reviews = open_reviews(mailing.recipient_rule, mailing.tournament)
        deadlines = _batch_deadlines(
            teams.values(),
            mailing.tournament,
            (mailing.subject, mailing.html_body, mailing.plain_body),
        )
        for recipient in recipients:
            email = (recipient.get("email") or "").strip()
            key = (recipient.get("team_id"), email.lower())
            if not email or key in seen:
                continue
            seen.add(key)
            team = teams.get(recipient.get("team_id"))
            if (
                mailing.fixed
                and uses_portal
                and team is not None
                and not team.contacts.filter(email__iexact=email).exists()
            ):
                # A saved address list permits ordinary mail, not minting a team's
                # portal link for someone whose contact access was removed.
                continue
            variables = {
                "tournament_name": mailing.tournament.name,
                "open_reviews": reviews.get(email.lower(), ""),
            }
            tracking_token = secrets.token_urlsafe(32)
            click_map: dict = {}
            if team is not None:
                variables = {
                    **_build_variables(
                        team,
                        mailing.tournament,
                        variables["open_reviews"],
                        texts=(mailing.subject, mailing.html_body, mailing.plain_body),
                        deadlines=deadlines,
                    ),
                    **variables,
                }
                portal_value, click_map = portal_link(
                    team,
                    tracking_token,
                    (mailing.subject, mailing.html_body, mailing.plain_body),
                    absolute_url,
                )
                variables["portal_url"] = portal_value
            row, was_created = OutboundEmail.objects.get_or_create(
                dedupe_key=fit_key(f"mailing:{mailing.pk}:{key[0] or 0}:{email.lower()}"),
                defaults=dict(
                    tournament=mailing.tournament,
                    mailing=mailing,
                    kind=mailing.purpose or Kind.COMPOSE,
                    team=team,
                    tracking_token=tracking_token,
                    click_map=click_map,
                    to_email=email,
                    subject=render_template(mailing.subject, variables),
                    html_body=render_template(mailing.html_body, variables, html=True),
                    plain_body=render_template(mailing.plain_body, variables),
                    status=Status.QUEUED,
                    send_after=now,
                ),
            )
            if was_created:
                row.record_event("queued")
                created += 1
        # Audited: when it went out. The entry reads scheduled -> sent (the claim is internal).
        changes = updated_changes(mailing, status=Mailing.Status.SENT)
        Mailing.objects.filter(pk=mailing.pk).update(status=Mailing.Status.SENT, updated_at=now)
        mailing.status = Mailing.Status.SENT
        log_change(mailing, action=LogEntry.Action.UPDATE, changes=changes)
    return created


def expand_due_mailings(now=None, *, failed: list[int] | None = None) -> int:
    """Expand every scheduled Mailing whose ``send_at`` has come. Returns the rows created;
    the ids of mailings that could not be expanded are appended to ``failed``."""
    now = now or timezone.now()
    total = 0
    due = Mailing.objects.filter(
        status=Mailing.Status.SCHEDULED, send_at__lte=now, tournament__is_archived=False
    ).select_related("tournament")
    for mailing in due.order_by("send_at", "id"):
        try:
            total += _expand(mailing, now) or 0
        except Exception:
            logger.exception("Mailing %s could not be expanded", mailing.pk)
            if failed is not None:
                failed.append(mailing.pk)
    return total


#: ``DrainResult.blocked`` while a site admin has not switched sending on (``core.sending_switch``).
SENDING_OFF = "sending is switched off"
SENDING_OFF_REASON = "Sending is switched off in Site settings."


def _hold(result: DrainResult, now, blocked: str, reason: str, *, dry_run: bool) -> DrainResult:
    """Stop the pass before it claims a row. The due rows stay queued and say why they wait:
    the Outgoing messages page shows the reason."""
    result.blocked = blocked
    if not dry_run:
        _outbox().filter(status=Status.QUEUED, send_after__lte=now).exclude(reason=reason).update(
            reason=reason
        )
    return result


def drain(now=None, *, dry_run: bool = False, planned=(), limit: int | None = None) -> DrainResult:
    """Send what is due, at most ``limit`` rows if given. Safe to call from several processes
    at once."""
    now = now or timezone.now()
    result = DrainResult()
    # Before the expansion: a due scheduled mailing stays scheduled (and can still be held as a
    # whole) while sending is off, and its recipient rule is evaluated when it can go out.
    if not sending_switch.sends_mail():
        return _hold(result, now, SENDING_OFF, SENDING_OFF_REASON, dry_run=dry_run)
    if not dry_run:
        # Sending is on again: a backlog bigger than one pass must not keep saying it is off.
        _outbox().filter(status=Status.QUEUED, reason=SENDING_OFF_REASON).update(reason="")
        expand_due_mailings(now, failed=result.unexpanded)
    if base_url_missing_in_production():
        return _hold(
            result, now, "no PUBLIC_BASE_URL", "PUBLIC_BASE_URL is not set.", dry_run=dry_run
        )
    if not dry_run:
        result.requeued_stale = _requeue_stale(now)
    claimed, blocked = _claim(now, dry_run=dry_run, planned=planned, limit=limit)
    result.blocked = blocked
    reads = TournamentReads()
    if dry_run:
        eligible = [d for d in claimed if not _drop_reason(deepcopy(d), now, reads)]
        result.would_send = [d.pk for d in eligible if d.pk is not None]
        result.would_send_new = sum(d.pk is None for d in eligible)
        return result
    if not claimed:
        return result
    connection = get_connection()
    try:
        for delivery in claimed:
            try:
                _send_one(delivery, connection, now, result, reads)
            except Exception:
                logger.exception("Notification %s could not be sent", delivery.pk)
                will_retry = delivery.attempts < MAX_ATTEMPTS
                _finish(
                    delivery,
                    status=Status.QUEUED if will_retry else Status.ERROR,
                    send_after=now + _retry_delay(delivery.attempts),
                    reason="Unexpected error while sending; see the server log.",
                )
                if will_retry:
                    result.retried += 1
                else:
                    result.failed += 1
    finally:
        connection.close()
    return result
