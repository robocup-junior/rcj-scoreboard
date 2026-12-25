"""The rows of the Outgoing mails page: what will go out, and what went out.

Three sources for the future, one for the past, merged into one list of ``MailRow``:

1. stored rows still waiting (``OutboundEmail`` queued or sending, with their reason);
2. scheduled ``Mailing`` rows, which have no ``OutboundEmail`` rows until their ``send_at``;
3. the planner's dry run: change notices that are held while the batching window runs, and
   reminders that have not fired yet (grouped per item and point, one row for the addresses).

Nothing here writes. The dry run is the planner's own (``plan_tournament(dry_run=True)``), so
what the page says is what the next passes would do.
"""

import datetime
from dataclasses import dataclass, field

from core.mail.models import Mailing, OutboundEmail
from core.models import Team
from core.notifications.message import fmt_when
from core.notifications.planner import is_urgent, plan_tournament, start_of
from core.text import counted

HORIZON = datetime.timedelta(days=7)


@dataclass
class MailRow:
    """One line of the page; the defaults are those of a row that waits."""

    when: datetime.datetime
    future: bool = True
    #: ``mail-<pk>``, ``mailing-<pk>`` or ``held-<email>``: what a row action names.
    key: str = ""
    to: list[str] = field(default_factory=list)
    subject: str = ""
    #: The calendar item the mail is about (title), "" for composed mail.
    about: str = ""
    category: str = ""  # the item's event category ("match", "shift", ...)
    #: Every mail type tag the row has (``OutboundEmail.types``).
    mail_types: list[str] = field(default_factory=list)
    status: str = OutboundEmail.Status.QUEUED
    status_label: str = OutboundEmail.Status.QUEUED.label
    pill_class: str = "mute"
    #: "queued · <reason>" for a future row: why and when it waits.
    reason: str = ""
    team_ids: set[int] = field(default_factory=set)
    team_label: str = ""
    league_ids: set[int] = field(default_factory=set)
    #: "urgent": the item starts within the short-notice warning time.
    urgent: bool = False
    #: The stored row (to open it), when there is one.
    pk: int | None = None
    can_open: bool = False
    actions: bool = False  # Send now / Don't send


def category_label(category: str) -> str:
    return category.replace("_", " ").replace(".", " ").capitalize() if category else ""


def _reminder_reason(up) -> str:
    minutes = round((up.start - up.when).total_seconds() / 60)
    if up.point.startswith("m") and minutes >= 0:
        if minutes % 1440 == 0 and minutes:
            return f"reminder {counted(minutes // 1440, 'day')} before"
        if minutes % 60 == 0 and minutes:
            return f"reminder {minutes // 60} h before"
        return f"reminder {minutes} min before"
    return "reminder"


def stored_rows(emails, now, tz) -> list[MailRow]:
    """``emails``: scoped, filtered ``OutboundEmail`` rows (with ``team`` and ``teams__league``
    already loaded)."""
    rows = []
    for mail in emails:
        future = mail.status in (OutboundEmail.Status.QUEUED, OutboundEmail.Status.SENDING)
        when = (mail.send_after or mail.created_at) if future else (mail.sent_at or mail.created_at)
        teams = list(mail.teams.all())
        if mail.team_id and mail.team not in teams:
            teams.append(mail.team)
        reason = ""
        if future:
            reason = mail.reason or (
                f"scheduled for {fmt_when(when, tz)}" if when > now else "waiting for the next pass"
            )
        rows.append(
            MailRow(
                when=when,
                future=future,
                key=f"mail-{mail.pk}",
                to=[mail.to_email] if mail.to_email else [],
                subject=mail.subject,
                about=(mail.payload or {}).get("heading", "") if mail.item_kind else "",
                category=mail.item_kind,
                mail_types=list(mail.types or [mail.kind]),
                status=mail.status,
                status_label=mail.get_status_display(),
                pill_class=mail.pill_class,
                reason=reason or mail.reason,
                team_ids={t.pk for t in teams},
                team_label=", ".join(t.name for t in teams) or mail.team_name,
                league_ids={t.league_id for t in teams if t.league_id},
                pk=mail.pk,
                actions=future and mail.status == OutboundEmail.Status.QUEUED,
            )
        )
    return rows


def mailing_rows(tournament, mailings, tz) -> list[MailRow]:
    from core.mail.recipients import People

    mailings, people = list(mailings), People(tournament)
    recipient_team_ids = {
        r["team_id"] for mailing in mailings for r in mailing.fixed_recipients if r.get("team_id")
    }
    team_leagues = dict(
        Team.objects.filter(pk__in=recipient_team_ids).values_list("pk", "league_id")
    )
    rows = []
    for mailing in mailings:
        who = mailing.who(people)
        team_ids = {r["team_id"] for r in mailing.fixed_recipients if r.get("team_id")}
        rows.append(
            MailRow(
                when=mailing.send_at,
                key=f"mailing-{mailing.pk}",
                to=[who],
                subject=mailing.subject,
                mail_types=[OutboundEmail.Kind.COMPOSE],
                reason=f"scheduled {fmt_when(mailing.send_at, tz)} · {who}",
                team_ids=team_ids,
                league_ids={team_leagues[tid] for tid in team_ids if tid in team_leagues},
                actions=True,
            )
        )
    return rows


def planned_rows(
    tournament, now, tz, *, horizon_all: bool, may_see_recipient=None
) -> list[MailRow]:
    """Held change notices and future reminders, from the planner's dry run."""
    conf = getattr(tournament, "notification_settings", None)
    if conf is None or not conf.enabled:
        return []
    team_leagues = dict(
        Team.objects.filter(league__tournament=tournament).values_list("pk", "league_id")
    )
    referee_leagues = set(
        tournament.leagues.filter(league_type="soccer").values_list("pk", flat=True)
    )
    rows = []
    groups: dict[tuple, MailRow] = {}
    for plan in plan_tournament(tournament, now, dry_run=True):
        if may_see_recipient is not None and not may_see_recipient(plan):
            continue
        pending = [st for st in plan.save if st.pending_since]
        if pending and (plan.held_until or plan.held):
            rows.append(
                MailRow(
                    when=plan.held_until or now,
                    key=f"held-{plan.email}",
                    to=[plan.email],
                    subject=f"Schedule changes for {tournament.name} ({counted(len(pending), 'item')})",
                    about=", ".join(sorted({st.title for st in pending}))[:200],
                    mail_types=[OutboundEmail.Kind.CHANGE],
                    reason=plan.held,
                    team_ids=set(plan.audience_team_ids),
                    league_ids={
                        team_leagues[tid] for tid in plan.audience_team_ids if tid in team_leagues
                    }
                    | (referee_leagues if plan.for_referee else set()),
                    urgent=any(is_urgent(start_of(st), now, conf) for st in pending),
                    actions=True,
                )
            )
        for up in plan.upcoming:
            if not horizon_all and up.when - now > HORIZON:
                continue
            key = (up.item_key, up.point, up.when)
            team_ids = {up.team_id} if up.team_id else set(plan.audience_team_ids)
            row = groups.get(key)
            if row is None:
                row = groups[key] = MailRow(
                    when=up.when,
                    key=f"reminder-{len(groups)}",
                    subject=f"Reminder: {up.title} at {fmt_when(up.start, tz)}",
                    about=up.title,
                    category=up.item_kind,
                    mail_types=[OutboundEmail.Kind.REMINDER],
                    reason=_reminder_reason(up),
                    urgent=is_urgent(up.start, now, conf),
                )
            row.to.append(plan.email)
            row.team_ids |= team_ids
            if up.league_id:
                row.league_ids.add(up.league_id)
    return rows + list(groups.values())


def sort_rows(rows: list[MailRow]) -> list[MailRow]:
    """Newest at the top: the furthest future first, then the most recent past."""
    return sorted(rows, key=lambda r: (r.when, r.key), reverse=True)


def scheduled_mailings(tournament):
    return Mailing.objects.filter(
        tournament=tournament, status=Mailing.Status.SCHEDULED, send_at__isnull=False
    ).order_by("send_at", "id")
