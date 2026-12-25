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
import time
from copy import deepcopy
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import get_connection
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.activity.audit import log_change, updated_changes
from core.mail.models import TEST_MODE_REASON, Mailing
from core.mail.recipients import evaluate
from core.mail.sending import queue_mailing, send_outbound_email
from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    SiteSettings,
    Team,
    Tournament,
    tournament_tz,
)
from core.notifications.archive_prompt import prompt_due
from core.notifications.audience import FollowerPrefs, audience
from core.notifications.items import items_by_scope
from core.notifications.message import change_part, fill, fmt_when, has_news, reminder_part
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


def _requeue_stale(now) -> None:
    def stale():
        return OutboundEmail.objects.filter(
            status=Status.SENDING,
            claimed_at__lt=now - CLAIM_TTL,
        )

    # A row that keeps killing the process must end too, like any other failing row.
    OutboundEmail.objects.filter(pk__in=stale().filter(attempts__gte=MAX_ATTEMPTS)).update(
        status=Status.ERROR, reason=f"Did not finish {MAX_ATTEMPTS} times; giving up."
    )
    OutboundEmail.objects.filter(pk__in=stale()).update(
        status=Status.QUEUED, reason="Earlier attempt did not finish; trying again."
    )


def _claim(now, *, dry_run: bool, planned, limit: int | None) -> tuple[list[OutboundEmail], str]:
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

    def item(self, tournament, recipient, key):
        """The recipient's own copy of the item ``key`` (as the planner picked it), or ``None``
        when it is not on their schedule. Teams that share an item share its key."""
        from core.notifications.planner import recipient_items

        by_scope = self._get(("items", tournament.pk), lambda: items_by_scope(tournament))
        return recipient_items(by_scope, recipient).get(key)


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
    expires = parse_datetime(delivery.payload.get("expires_at", ""))
    if expires and expires <= now:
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
            if delivery.item_key:
                item = reads.item(tournament, recipient, delivery.item_key)
                if item is None or item.cancelled or item.finished:
                    return "The reminder's item is no longer on the schedule."
                if item.start != expires:
                    return "The reminder's start time has changed."
            if not _keep_current_content(delivery, conf, recipient, item):
                return (
                    "The message types are switched off or their notification roles were removed."
                )
    return ""


def _parts_now(delivery, item, tz) -> list[dict]:
    """The parts of a waiting reminder as ``item``, which starts when it did, is now: writing
    them again keeps the reminder, whose point is used up."""
    parts = [reminder_part(item, tz)] if Kind.REMINDER in delivery.types else []
    if Kind.CHANGE in delivery.types:
        state = NotifiedItemState(
            title=item.title,
            item_key=item.key,
            notified_fp=delivery.payload["change_from"],
            current_fp={**item.fp, "_scope": list(item.scope)},
        )
        # A change taken back while the reminder waited is no longer said.
        if has_news(state, tz):
            parts.append(change_part(state, tz, in_reminder=bool(parts)))
    return parts


def _scope_is_current(recipient, scope) -> bool:
    if scope is None:  # an item gone since before scopes were kept: never guess a followed team
        return not isinstance(recipient.optin, FollowerPrefs)
    kind, pk = scope
    return (
        (kind, pk) in recipient.extra_scopes
        or (kind == "team" and pk in recipient.all_team_ids)
        or (kind == "referee" and pk in recipient.referee_ids)
    )


def _keep_current_content(delivery, conf, recipient, item) -> bool:
    """Retain only content still enabled and covered by the recipient's current roles; False
    when nothing is left."""
    allowed = set()
    if conf.reminders_enabled and recipient.optin.reminders:
        allowed.add(Kind.REMINDER)
    if conf.changes_enabled and recipient.optin.changes:
        allowed.add(Kind.CHANGE)
    parts = delivery.payload.get("parts", [])
    if item is not None and (
        delivery.payload["item_fp"] != item.fp
        # It reaches them through another team or seat than when it was queued.
        or all(p["scope"] != list(item.scope) for p in parts)
    ):
        parts = _parts_now(delivery, item, tournament_tz(delivery.tournament))
    kept = [p for p in parts if p["type"] in allowed and _scope_is_current(recipient, p["scope"])]
    if not kept:
        return False
    team_ids = {p["scope"][1] for p in kept if p["scope"] and p["scope"][0] == "team"}
    teams = Team.objects.select_related("league").in_bulk(team_ids)
    fill(delivery, recipient, kept, teams, item)
    # A follower gets nothing about a team without a link to stop following it.
    return delivery.payload.get("follow_stops") != []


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
            rendered = render_delivery(mail)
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
        result.dropped += 1  # archiving deleted the claimed row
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


def expand(mailing: Mailing, now) -> int | None:
    """Turn one scheduled Mailing into queued rows; returns how many. ``None``: something else
    took it first."""
    with transaction.atomic():
        # The conditional update is the claim: of two passes (or a pass and "Don't send")
        # exactly one changes the status, the other sees 0 rows and does nothing.
        if not Mailing.objects.filter(pk=mailing.pk, status=Mailing.Status.SCHEDULED).update(
            status=Mailing.Status.SENDING, updated_at=timezone.now()
        ):
            return None
        if mailing.fixed:
            recipients = mailing.fixed_recipients
        else:
            recipients = evaluate(mailing.recipient_rule, mailing.tournament).addresses()
        created = sum(1 for _ in queue_mailing(mailing, recipients, absolute_url, due=now))
        # Audited: when it went out. The entry reads scheduled -> sent (the claim is internal).
        changes = updated_changes(mailing, status=Mailing.Status.SENT)
        Mailing.objects.filter(pk=mailing.pk).update(status=Mailing.Status.SENT, updated_at=now)
        mailing.status = Mailing.Status.SENT
        log_change(mailing, changes=changes)
    return created


def expand_due_mailings(now) -> list[int]:
    """Expand every scheduled Mailing whose ``send_at`` has come; returns the ids of those that
    could not be expanded."""
    failed = []
    due = Mailing.objects.filter(
        status=Mailing.Status.SCHEDULED, send_at__lte=now, tournament__is_archived=False
    ).select_related("tournament")
    for mailing in due.order_by("send_at", "id"):
        try:
            expand(mailing, now)
        except Exception:
            logger.exception("Mailing %s could not be expanded", mailing.pk)
            failed.append(mailing.pk)
    return failed


#: ``DrainResult.blocked`` while a site admin has not switched sending on (``SiteSettings.sends_mail``).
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
    if not SiteSettings.sends_mail():
        return _hold(result, now, SENDING_OFF, SENDING_OFF_REASON, dry_run=dry_run)
    if not dry_run:
        # Sending is on again: a backlog bigger than one pass must not keep saying it is off.
        _outbox().filter(status=Status.QUEUED, reason=SENDING_OFF_REASON).update(reason="")
        result.unexpanded = expand_due_mailings(now)
    if base_url_missing_in_production():
        return _hold(
            result, now, "no PUBLIC_BASE_URL", "PUBLIC_BASE_URL is not set.", dry_run=dry_run
        )
    if not dry_run:
        _requeue_stale(now)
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
