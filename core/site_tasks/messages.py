"""Site tasks about messages: the scheduler stopped, the mail server refuses every message, or
sending is switched off while a tournament runs. See :mod:`core.site_tasks`."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.urls import reverse

from core.models import NotifierStatus, OutboundEmail, SiteSettings, Tournament
from core.models.hours import tournament_tz
from core.notifications.models import base_url_missing_in_production
from core.setup.todo_rules import SITE, TodoKind
from core.site_tasks import SiteTask

#: Why an alarm about the whole site (messages, mail server, backups, disk) cannot be switched
#: off: acknowledging it says someone is on it, but nobody may hide it for good.
ALWAYS = "Site admins must see it until it is fixed."

KINDS = (
    TodoKind(
        "messages_stopped",
        "Messages are not going out",
        SITE,
        help="As soon as the scheduler stops, planning fails or the site's address is missing.",
        site=True,
        urgent=True,
        always=ALWAYS,
    ),
    TodoKind(
        "mail_refused",
        "The e-mail server refuses messages",
        SITE,
        limit=5,
        lowest=2,
        highest=50,
        unit="messages in a row",
        site=True,
        urgent=True,
        always=ALWAYS,
    ),
    TodoKind(
        "sending_off",
        "Sending is off during a tournament",
        SITE,
        help="As soon as messages wait on a day of a tournament.",
        site=True,
    ),
)

LINK_TEXT = "Sending messages"


def tasks(now, rules) -> list[SiteTask]:
    url = reverse("core:mail_sending")
    items = []
    if rules.on("messages_stopped") and (problem := _scheduler_problem(now)):
        items.append(
            SiteTask(
                step="messages_stopped",
                title="Messages are not going out.",
                action=f"{problem} Start the scheduler again or fix the error on the server.",
                url=url,
                link_text=LINK_TEXT,
                persistent=True,
                level="danger",
            )
        )
    if rules.on("mail_refused") and _mail_refused(rules.limit("mail_refused"), now):
        count = rules.limit("mail_refused")
        items.append(
            SiteTask(
                step="mail_refused",
                title=f"The e-mail server refused the last {count} messages.",
                action="Check the e-mail server and its settings (EMAIL_HOST, the password).",
                url=url,
                link_text=LINK_TEXT,
                persistent=True,
                level="danger",
            )
        )
    if rules.on("sending_off") and _sending_off_while_running(now):
        items.append(
            SiteTask(
                step="sending_off",
                title="Sending is switched off while a tournament runs and messages wait.",
                action="Switch on sending in the site settings, or leave it off on purpose.",
                url=url,
                link_text=LINK_TEXT,
            )
        )
    return items


def _scheduler_problem(now) -> str:
    """Why messages are not going out (the scheduler's own runs, not "Run now"), or "". A site
    whose scheduler never ran has no status row: that is a problem on the real server, while a
    test copy may well run without a scheduler."""
    status = NotifierStatus.current()
    if status is None:
        return "" if settings.MAIL_TEST_MODE else "The scheduler has never run."
    return status.health_problem(now)


#: How far back the mail server's answers count.
RECENT = timedelta(days=7)


def _mail_refused(limit: int, now) -> bool:
    """The newest ``limit`` send attempts all failed. A row records its latest attempt: claimed
    (``claimed_at``) or sent inline when it was created, and failed when it ended in error or
    waits for a retry. Its order puts a message sent since the first failure among the newest,
    so "no message went out since" needs no second query. Test mode delivers nothing, and a
    missing ``PUBLIC_BASE_URL`` is ``messages_stopped``."""
    if settings.MAIL_TEST_MODE or base_url_missing_in_production():
        return False
    Status = OutboundEmail.Status
    failed = Q(status=Status.ERROR) | Q(status=Status.QUEUED, attempts__gt=0)
    sent = Q(status__in=(Status.SENT, Status.OPENED, Status.CLICKED))
    # Only the last week's messages: no scan of the whole history, and an old refusal followed
    # by a quiet week is no evidence that the server refuses now.
    newest = (
        OutboundEmail.objects.filter(failed | sent, created_at__gte=now - RECENT)
        .annotate(tried=Coalesce("claimed_at", "created_at"))
        .order_by("-tried", "-id")
        .values_list("status", flat=True)[:limit]
    )
    outcomes = list(newest)
    return len(outcomes) == limit and set(outcomes) <= {Status.ERROR, Status.QUEUED}


def _sending_off_while_running(now) -> bool:
    """Sending is off for the whole site while messages wait and a tournament runs: today, in
    its own zone, is one of its days. A test copy sends nothing anyway, so it stays silent."""
    return (
        not settings.MAIL_TEST_MODE
        and not SiteSettings.sends_mail()
        and OutboundEmail.objects.filter(status=OutboundEmail.Status.QUEUED).exists()
        and _a_tournament_runs(now)
    )


def _a_tournament_runs(now) -> bool:
    """A tournament that is not archived has today as one of its days, in its own zone. The
    query keeps the tournaments whose days are near today in any zone (a day either side)."""
    today = now.date()
    near = Tournament.objects.filter(
        is_archived=False,
        start_date__lte=today + timedelta(days=1),
        end_date__gte=today - timedelta(days=1),
    )
    return any(
        tournament.start_date
        <= now.astimezone(tournament_tz(tournament)).date()
        <= tournament.end_date
        for tournament in near
    )
