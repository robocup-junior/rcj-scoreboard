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

from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop, ngettext, pgettext, pgettext_lazy

from core.i18n.marks import pgettext_noop
from core.mail.models import Mailing, OutboundEmail
from core.models import Team
from core.notifications.planner import plan_tournament, short_notice_minutes
from core.notifications.wording import fmt_when

HORIZON = datetime.timedelta(days=7)

#: ``MailRow.source`` values.
QUEUED, MAILING, HELD, REMINDER, SENT = "queued", "mailing", "held", "reminder", "sent"


#: The built-in categories by key, as ``category_label`` words them.
CATEGORY_LABELS = (
    gettext_noop("Match"),
    gettext_noop("Shift"),
    gettext_noop("Briefing"),
    gettext_noop("Lunch"),
    gettext_noop("Interview"),
    gettext_noop("Technical challenge"),
    gettext_noop("Presentation"),
    gettext_noop("Recap"),
    gettext_noop("Ceremony"),
    gettext_noop("Award"),
    gettext_noop("Other"),
)
#: What the pills of a row show: the keys of the built-in categories and of the message types.
PILLS = (
    pgettext_noop("pill", "match"),
    pgettext_noop("pill", "shift"),
    pgettext_noop("pill", "briefing"),
    pgettext_noop("pill", "lunch"),
    pgettext_noop("pill", "interview"),
    pgettext_noop("pill", "technical_challenge"),
    pgettext_noop("pill", "presentation"),
    pgettext_noop("pill", "recap"),
    pgettext_noop("pill", "ceremony"),
    pgettext_noop("pill", "award"),
    pgettext_noop("pill", "other"),
    pgettext_noop("pill", "compose"),
    pgettext_noop("pill", "enquiry"),
    pgettext_noop("pill", "welcome"),
    pgettext_noop("pill", "reminder"),
    pgettext_noop("pill", "change"),
    pgettext_noop("pill", "follow_confirm"),
    pgettext_noop("pill", "handin_reminder"),
    pgettext_noop("pill", "review_digest"),
    pgettext_noop("pill", "archive_prompt"),
    pgettext_noop("pill", "volunteer"),
)
QUEUED_LABEL = pgettext_lazy("message state", "Queued")


@dataclass
class MailRow:
    source: str
    when: datetime.datetime
    future: bool
    #: ``mail-<pk>``, ``mailing-<pk>`` or ``held-<email>``: what a row action names.
    key: str = ""
    to: list[str] = field(default_factory=list)
    subject: str = ""
    #: The calendar item the mail is about (title), "" for composed mail.
    about: str = ""
    category: str = ""  # the item's event category ("match", "shift", ...)
    mail_type: str = ""  # ``OutboundEmail.Kind`` value
    mail_type_label: str = ""
    #: Every mail type tag the row has (``OutboundEmail.types``); ``mail_type`` is the first.
    mail_types: list[str] = field(default_factory=list)
    status: str = ""  # a filter value: queued, sending, sent, opened, clicked, error, dropped
    status_label: str = ""
    pill_class: str = "mute"
    #: "queued · <reason>" for a future row: why and when it waits.
    reason: str = ""
    team_ids: set[int] = field(default_factory=set)
    team_label: str = ""
    league_ids: set[int] = field(default_factory=set)
    for_referee: bool = False
    #: "urgent": the item starts within the short-notice warning time.
    urgent: bool = False
    #: The stored row (to open it), when there is one.
    pk: int | None = None
    can_open: bool = False
    actions: bool = False  # Send now / Don't send
    #: A waiting row whose body links to the test-mode address (Rewrite links to this server).
    rewritable: bool = False

    @property
    def category_name(self) -> str:
        return pgettext("pill", self.category)

    @property
    def mail_type_names(self) -> list[str]:
        return [pgettext("pill", tag) for tag in self.mail_types]


def category_label(category: str) -> str:
    if not category:
        return ""
    label = category.replace("_", " ").replace(".", " ").capitalize()
    return _(label)


def _reminder_reason(up) -> str:
    minutes = round((up.start - up.when).total_seconds() / 60)
    if up.point.startswith("m") and minutes >= 0:
        if minutes % 1440 == 0 and minutes:
            days = minutes // 1440
            text = ngettext("reminder %(count)s day before", "reminder %(count)s days before", days)
            return text % {"count": days}
        if minutes % 60 == 0 and minutes:
            return _("reminder %(count)s h before") % {"count": minutes // 60}
        return _("reminder %(count)s min before") % {"count": minutes}
    return pgettext("pill", "reminder")


def _changes_subject(tournament, count: int) -> str:
    text = ngettext(
        "Schedule changes for %(tournament)s (%(count)s item)",
        "Schedule changes for %(tournament)s (%(count)s items)",
        count,
    )
    return text % {"tournament": tournament.name, "count": count}


def stored_rows(emails, now, tz) -> list[MailRow]:
    """``emails``: scoped, filtered ``OutboundEmail`` rows (with ``team`` and ``teams__league``
    already loaded)."""
    rows = []
    old_base = settings.MAIL_TEST_BASE_URL
    for mail in emails:
        future = mail.status in (OutboundEmail.Status.QUEUED, OutboundEmail.Status.SENDING)
        when = (mail.send_after or mail.created_at) if future else (mail.sent_at or mail.created_at)
        teams = list(mail.teams.all())
        if mail.team_id and mail.team not in teams:
            teams.append(mail.team)
        reason = ""
        if future:
            reason = mail.reason_text or (
                _("scheduled for %(when)s") % {"when": fmt_when(when, tz)}
                if when > now
                else _("waiting for the next pass")
            )
        rows.append(
            MailRow(
                source=QUEUED if future else SENT,
                when=when,
                future=future,
                key=f"mail-{mail.pk}",
                to=[mail.to_email] if mail.to_email else [],
                subject=mail.subject,
                about=(mail.payload or {}).get("heading", "") if mail.item_kind else "",
                category=mail.item_kind,
                mail_type=mail.kind,
                mail_type_label=mail.get_kind_display(),
                mail_types=list(mail.types or [mail.kind]),
                status=mail.status,
                status_label=mail.get_status_display(),
                pill_class=mail.pill_class,
                reason=reason or mail.reason_text,
                team_ids={t.pk for t in teams},
                team_label=", ".join(t.name for t in teams) or mail.team_name,
                league_ids={t.league_id for t in teams if t.league_id},
                for_referee=mail.for_referee,
                pk=mail.pk,
                actions=future and mail.status == OutboundEmail.Status.QUEUED,
                rewritable=future
                and mail.status == OutboundEmail.Status.QUEUED
                and bool(old_base)
                and old_base in (mail.html_body + mail.plain_body),
            )
        )
    return rows


def mailing_rows(mailings, tz) -> list[MailRow]:
    mailings = list(mailings)
    recipient_team_ids = {
        r["team_id"] for mailing in mailings for r in mailing.fixed_recipients if r.get("team_id")
    }
    team_leagues = dict(
        Team.objects.filter(pk__in=recipient_team_ids).values_list("pk", "league_id")
    )
    rows = []
    for mailing in mailings:
        who = mailing.who
        team_ids = {r["team_id"] for r in mailing.fixed_recipients if r.get("team_id")}
        rows.append(
            MailRow(
                source=MAILING,
                when=mailing.send_at,
                future=True,
                key=f"mailing-{mailing.pk}",
                to=[who],
                subject=mailing.subject,
                mail_type=OutboundEmail.Kind.COMPOSE,
                mail_type_label=OutboundEmail.Kind.COMPOSE.label,
                mail_types=[OutboundEmail.Kind.COMPOSE],
                status=OutboundEmail.Status.QUEUED,
                status_label=QUEUED_LABEL,
                reason=_("scheduled %(when)s · %(who)s")
                % {"when": fmt_when(mailing.send_at, tz), "who": who},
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
    warn = datetime.timedelta(minutes=short_notice_minutes(conf))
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
            when = plan.held_until or now
            starts = []
            for st in pending:
                fp = st.current_fp or st.notified_fp or {}
                if fp.get("start"):
                    starts.append(datetime.datetime.fromisoformat(fp["start"]))
            rows.append(
                MailRow(
                    source=HELD,
                    when=when,
                    future=True,
                    key=f"held-{plan.email}",
                    to=[plan.email],
                    subject=_changes_subject(tournament, len(pending)),
                    about=", ".join(sorted({st.title for st in pending}))[:200],
                    mail_type=OutboundEmail.Kind.CHANGE,
                    mail_type_label=OutboundEmail.Kind.CHANGE.label,
                    mail_types=[OutboundEmail.Kind.CHANGE],
                    status=OutboundEmail.Status.QUEUED,
                    status_label=QUEUED_LABEL,
                    reason=plan.held,
                    team_ids=set(plan.audience_team_ids),
                    league_ids={
                        team_leagues[tid] for tid in plan.audience_team_ids if tid in team_leagues
                    }
                    | (referee_leagues if plan.for_referee else set()),
                    for_referee=plan.for_referee,
                    urgent=any(s - now <= warn for s in starts),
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
                    source=REMINDER,
                    when=up.when,
                    future=True,
                    key=f"reminder-{len(groups)}",
                    subject=_("Reminder: %(item)s at %(when)s")
                    % {"item": up.title, "when": fmt_when(up.start, tz)},
                    about=str(up.title),
                    category=up.item_kind,
                    mail_type=OutboundEmail.Kind.REMINDER,
                    mail_type_label=OutboundEmail.Kind.REMINDER.label,
                    mail_types=[OutboundEmail.Kind.REMINDER],
                    status=OutboundEmail.Status.QUEUED,
                    status_label=QUEUED_LABEL,
                    reason=_reminder_reason(up),
                    urgent=up.start - now <= warn,
                )
            row.to.append(plan.email)
            row.team_ids |= team_ids
            if up.league_id:
                row.league_ids.add(up.league_id)
            row.for_referee = row.for_referee or plan.for_referee
    return rows + list(groups.values())


def sort_rows(rows: list[MailRow]) -> list[MailRow]:
    """Newest at the top: the furthest future first, then the most recent past."""
    return sorted(rows, key=lambda r: (r.when, r.key), reverse=True)


def scheduled_mailings(tournament):
    return Mailing.objects.filter(
        tournament=tournament, status=Mailing.Status.SCHEDULED, send_at__isnull=False
    ).order_by("send_at", "id")
