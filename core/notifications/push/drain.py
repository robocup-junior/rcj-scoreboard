"""Sending the queued push messages (#746).

They are ``OutboundEmail`` rows of the channel ``push``, one for each person and message, and go to
every phone of the person that takes notifications. ``payload["phones"]`` keeps what each phone's
send gave, so a retry reaches only those that are left. The mail outbox's rules hold here too: the
same last check before sending (``outbox._drop_reason``), the same retry times and number of
attempts, a pause while sending is switched off, and test mode. Each row is claimed in its own
short transaction and sent outside one. A worker that dies in between leaves a ``sending`` row
that is tried again after ``CLAIM_TTL``, so a message can rarely arrive twice.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.app_api import devices
from core.mail.models import TEST_MODE_REASON, OutboundEmail
from core.models import AppDevice, NotificationSettings, NotifiedItemState, SiteSettings
from core.notifications import outbox
from core.notifications.audience import push_audience
from core.notifications.items import all_items
from core.notifications.models import CHANNEL_PUSH
from core.notifications.push import fcm, message
from core.notifications.push.result import end

logger = logging.getLogger(__name__)

Status = OutboundEmail.Status

#: How the reason starts when only the person's phones are the problem.
TOKEN_REFUSED = "The phone no longer takes notifications"
#: Accepted for a phone whose app gave no key: it shows only that there is news.
SENT_NEUTRAL = "sent without the text"
#: How long a pass may take: the scheduler sends mail again after it. A Run now waits in a request.
PASS_SECONDS = 40
MANUAL_SECONDS = 10
#: How long one reading of a tournament's people and schedule serves the checks of a pass.
CHECK_SECONDS = 5


@dataclass
class PushResult:
    sent: int = 0
    dropped: int = 0
    retried: int = 0
    failed: int = 0


class _Checks:
    """Whether a row still fits, reading each tournament's people and schedule once for the many
    rows a published change queues together."""

    def __init__(self):
        self._read = {}

    def _tournament(self, pk):
        found = self._read.get(pk)
        if found is None or time.monotonic() - found[0] > CHECK_SECONDS:
            conf = (
                NotificationSettings.objects.select_related("tournament")
                .filter(tournament_id=pk)
                .first()
            )
            live = conf is not None and conf.enabled and not conf.tournament.is_archived
            people = push_audience(conf.tournament) if live else {}
            items = all_items(conf.tournament) if live else []
            found = self._read[pk] = (time.monotonic(), conf, people, items)
        return found[1:]

    def drop_reason(self, row, now) -> str:
        conf, people, items = self._tournament(row.tournament_id)
        # Two seats can share an item's key; the row knows which seats it is for.
        scopes = row.payload.get("scopes") or []
        mine = {i.key: i for i in items if list(i.scope) in scopes}
        return outbox._drop_reason(row, now, conf=conf, recipients=people, items=mine)


def _push():
    return OutboundEmail.objects.filter(channel=CHANNEL_PUSH)


def last_problem() -> str:
    """The newest failure of the last 7 days that is not about a person's phones, or ""."""
    week = timezone.now() - dt.timedelta(days=7)
    row = (
        _push()
        .filter(status=Status.ERROR, created_at__gt=week)
        .exclude(reason__startswith=TOKEN_REFUSED)
        .order_by("-created_at")
        .first()
    )
    return f"{row.created_at:%Y-%m-%d %H:%M} UTC: {row.reason}" if row else ""


def _requeue_stale(now) -> None:
    stale = _push().filter(status=Status.SENDING, claimed_at__lt=now - outbox.CLAIM_TTL)
    for row in stale.filter(attempts__gte=outbox.MAX_ATTEMPTS):
        reason = f"Did not finish {outbox.MAX_ATTEMPTS} times; giving up."
        _settle(row, **end(row, Status.ERROR, reason))
    stale.update(status=Status.QUEUED, reason="Earlier attempt did not finish; trying again.")


def _claim(now) -> OutboundEmail | None:
    with transaction.atomic():
        row = (
            _push()
            .select_for_update(skip_locked=True, of=("self",))
            .select_related("tournament")
            .filter(status=Status.QUEUED, send_after__lte=now)
            .order_by("send_after", "pk")
            .first()
        )
        if row is None:
            return None
        row.status = Status.SENDING
        row.attempts += 1
        row.claimed_at = now
        row.save(update_fields=["status", "attempts", "claimed_at"])
    return row


def _claimed(row):
    """The row, as long as this pass still holds it."""
    return _push().filter(pk=row.pk, status=Status.SENDING, claimed_at=row.claimed_at)


def _settle(row, **fields) -> None:
    """Close the claim. A row somebody else closed meanwhile (the person signed out, the
    tournament was archived) keeps what it says."""
    _claimed(row).update(**fields)


def _drop(row, reason) -> None:
    fields = end(row, Status.DROPPED, reason)
    expires = row.payload.get("expires_at")
    with transaction.atomic():
        if (
            row.kind == OutboundEmail.Kind.REMINDER
            and expires
            and not row.reached_a_phone
            and reason in outbox.REPLANNED_REASONS
        ):
            # As for mail: an item that comes back is due its reminder again.
            NotifiedItemState.objects.filter(
                tournament_id=row.tournament_id,
                channel=CHANNEL_PUSH,
                email__iexact=row.to_email,
                item_key=row.item_key,
                reminded_points__start=expires,
            ).update(reminded_for=None, reminded_points={})
            fields["dedupe_key"] = None
        _settle(row, **fields)


def _retry_or_fail(row, now, reason: str, wait=None) -> bool:
    """Put the row back for a later attempt, or end it after the last one."""
    if row.attempts >= outbox.MAX_ATTEMPTS:
        _settle(
            row,
            status=Status.ERROR,
            reason=f"{reason}. Sending failed {row.attempts} times; giving up.",
        )
        return False
    at = now + max(outbox._retry_delay(row.attempts), wait or dt.timedelta())
    _settle(
        row,
        status=Status.QUEUED,
        send_after=at,
        reason=f"{reason}. Sending failed (attempt {row.attempts}); "
        f"trying again at {at:%H:%M} UTC.",
    )
    return True


def _sent(row, reason="") -> None:
    now = timezone.now()
    _settle(
        row,
        status=Status.SENT,
        sent_at=now,
        reason=reason,
        events=[*row.events, {"time": now.isoformat(), "event": "sent"}],
    )


class _Pass:
    def __init__(self, now, sender, stop):
        self.now = now
        self.sender = sender
        self.stop = stop
        self.checks = _Checks()
        self.result = PushResult()

    def _send(self, row, device) -> fcm.Outcome:
        if self.sender is None:
            self.sender = fcm.configured_sender()
        return self.sender.send(device.push_token, message.for_row(row, device, self.now))

    def handle(self, row) -> None:
        done = dict(row.payload.get("phones") or {})
        phones = [
            device
            for device in AppDevice.objects.taking_push()
            .filter(user__email__iexact=row.to_email)
            .order_by("pk")
            if str(device.pk) not in done
        ]
        reason = self.checks.drop_reason(row, self.now)
        if not reason and not phones and not done:
            reason = devices.NO_PHONE
        if reason:
            self.result.sent += row.reached_a_phone
            self.result.dropped += not row.reached_a_phone
            _drop(row, reason)
            return
        # The check brings a waiting notice up to date: keep the log at what is sent.
        _settle(
            row,
            kind=row.kind,
            types=row.types,
            subject=row.subject,
            payload=row.payload,
            for_referee=row.for_referee,
        )
        if settings.MAIL_TEST_MODE:
            _sent(row, TEST_MODE_REASON)
            self.result.sent += 1
            return
        waiting = []
        for index, device in enumerate(phones):
            if index and time.monotonic() > self.stop:
                waiting += [(None, None)] * (len(phones) - index)
                break
            if not _claimed(row).exists():  # stopped meanwhile: the row says why
                self.result.dropped += 1
                return
            if not AppDevice.objects.taking_push().filter(
                pk=device.pk, push_token=device.push_token
            ):
                continue  # signed out or switched off while the phones before it were tried
            try:
                outcome = self._send(row, device)
            except fcm.NotConfigured as exc:
                logger.warning("Push %s failed: %s", row.pk, exc)
                _settle(row, **end(row, Status.ERROR, str(exc)))
                self.result.failed += 1
                return
            if outcome.kind == fcm.RETRY:
                waiting.append((outcome.code, outcome.retry_after))
                continue
            taken = fcm.SENT if device.push_key else SENT_NEUTRAL
            done[str(device.pk)] = taken if outcome.kind == fcm.SENT else outcome.code
            if outcome.kind == fcm.DEAD:
                done[str(device.pk)] = f"{TOKEN_REFUSED} ({outcome.code})"
                devices.forget_push_token(device.pk, device.push_token)
            elif outcome.kind != fcm.SENT:
                logger.warning("Push %s failed: %s", row.pk, outcome.code)
            row.payload = {**row.payload, "phones": done}
            _settle(row, payload=row.payload)
        self._finish(row, done, waiting)

    def _finish(self, row, done, waiting) -> None:
        """The row's result over all phones: sent when one of them took it."""
        reached = row.reached_a_phone
        if waiting:
            codes = [code for code, _wait in waiting if code]
            if not codes:  # only the pass's time was up
                _settle(row, status=Status.QUEUED, attempts=max(0, row.attempts - 1), reason="")
                self.result.retried += 1
                return
            wait = max((wait for _code, wait in waiting if wait), default=None)
            if row.attempts < outbox.MAX_ATTEMPTS or not reached:
                again = _retry_or_fail(row, self.now, f"Push service: {codes[0]}", wait)
                self.result.retried += again
                self.result.failed += not again
                return
        if not done and not waiting:
            _drop(row, devices.NO_PHONE)
            self.result.dropped += 1
            return
        problems = [text for text in done.values() if text not in (fcm.SENT, SENT_NEUTRAL)]
        problems += [code for code, _wait in waiting if code]
        if reached:
            total = len(done) + len(waiting)
            neutral = list(done.values()).count(SENT_NEUTRAL)
            notes = [f"{len(problems)} of {total} phones did not take it."] if problems else []
            if neutral:
                notes.append(f"{neutral} of {total} phones show only that there is news.")
            _sent(row, " ".join(notes))
            self.result.sent += 1
            return
        # What is about the service comes first: the admin's page shows it.
        first = next((p for p in problems if not p.startswith(TOKEN_REFUSED)), None)
        _settle(
            row,
            status=Status.ERROR,
            reason=f"Push service: {first}" if first else f"{problems[0]}.",
        )
        self.result.failed += 1


def drain_push(now=None, *, sender=None, manual: bool = False) -> PushResult:
    """Send what is due, up to ``PUSH_SEND_PER_MINUTE`` and the time a pass has."""
    now = now or timezone.now()
    stop = time.monotonic() + (MANUAL_SECONDS if manual else PASS_SECONDS)
    run = _Pass(now, sender, stop)
    if not _push().filter(status__in=[Status.QUEUED, Status.SENDING]).exists():
        return run.result
    _requeue_stale(now)
    waiting = _push().filter(status=Status.QUEUED)
    if not SiteSettings.sends_mail():
        waiting.filter(send_after__lte=now).update(reason=outbox.SENDING_OFF_REASON)
        return run.result
    waiting.filter(reason=outbox.SENDING_OFF_REASON).update(reason="")
    used = _push().filter(sent_at__gt=now - dt.timedelta(minutes=1)).count()
    for _ in range(settings.PUSH_SEND_PER_MINUTE - used):
        if time.monotonic() > stop:
            break
        row = _claim(now)
        if row is None:
            break
        try:
            run.handle(row)
        except Exception:
            logger.exception("Push %s could not be sent", row.pk)
            again = _retry_or_fail(row, now, "Unexpected error, see the server log")
            run.result.retried += again
            run.result.failed += not again
    return run.result
