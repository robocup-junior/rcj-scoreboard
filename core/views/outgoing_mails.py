"""Outgoing mails: one page for what will go out and what went out (CONCEPT2-2 c, MAIL-20 b).

One table sorted by time, newest first, with a "now" divider between what is still to come
and what has gone. Filters are multi-selects (``getlist``): Team, League, Event category,
Mail type, Status; plus Day and a search. Rows that are still to come can be sent now or not
sent, behind a confirmation that says what changes.
"""

import contextlib
import datetime
from functools import reduce
from operator import or_
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Case, Q, When
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from core.activity.audit import log_change
from core.mail.models import Mailing, OutboundEmail
from core.mail.views import _MailScopeMixin
from core.mixins import TournamentLockedPostMixin
from core.models import NotificationSettings, NotifiedItemState, Team, tournament_tz
from core.notifications import upcoming
from core.notifications.audience import audience, push_audience
from core.notifications.models import CHANNEL_CHOICES, CHANNEL_EMAIL, CHANNEL_PUSH
from core.notifications.outbox import _expand
from core.notifications.planner import plan_tournament
from core.notifications.push.result import end
from core.notifications.wording import fmt_when
from core.web.picklists import league_options, team_groups

LOG_LIMIT = 300
Status = OutboundEmail.Status
#: The channels messages go out on.
CHANNELS = {c: label for c, label in CHANNEL_CHOICES if c in (CHANNEL_EMAIL, CHANNEL_PUSH)}


def _ints(values) -> set[int]:
    return {int(v) for v in values if str(v).isdigit()}


class _OutgoingScope(_MailScopeMixin):
    """What the caller may see: stored mail through ``detail_emails`` (hosts all; a committee
    its sports' teams, plus referee mail with ``referees.manage``); mail still to come that is
    not stored yet through the same teams."""

    def scoped_emails(self):
        return self.detail_emails()

    def may_see_recipient(self, plan) -> bool:
        if self.staff.everything:
            return True
        return bool(plan.recipient_sports & set(self.mail_sports())) or (
            plan.for_referee and self.sees_referees()
        )

    def scoped_mailings(self, mailings):
        if self.staff.everything:
            return mailings
        return mailings.filter(created_by=self.request.user)


class Filters:
    """The page's filters, read once from ``GET``."""

    def __init__(self, get, tz: ZoneInfo, now, leagues):
        """``leagues``: the leagues the page offers, the only ones a league filter may name."""
        self.leagues = leagues
        self.team = _ints(get.getlist("team"))
        self.league = _ints(get.getlist("league"))
        self.category = {c for c in get.getlist("category") if c}
        self.mail_type = {t for t in get.getlist("type") if t in OutboundEmail.Kind.values}
        self.status = {s for s in get.getlist("status") if s in OutboundEmail.Status.values}
        self.channel = {c for c in get.getlist("channel") if c in CHANNELS}
        self.q = (get.get("q") or "").strip()
        self.days = set()
        for value in get.getlist("day"):
            with contextlib.suppress(ValueError):
                self.days.add(datetime.date.fromisoformat(value))
        self.show_all = get.get("horizon") == "all"
        self.earlier = get.get("earlier") == "1"
        self.tz = tz
        self.today_start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)

    @property
    def active(self) -> bool:
        return bool(
            self.team
            or self.league
            or self.category
            or self.mail_type
            or self.status
            or self.channel
            or self.q
            or self.days
        )

    def stored(self, qs):
        if self.team:
            qs = qs.filter(Q(team_id__in=self.team) | Q(teams__in=self.team))
        if self.league:
            sports = set(
                self.leagues.filter(pk__in=self.league).values_list("league_type", flat=True)
            )
            qs = qs.filter(
                Q(team__league_id__in=self.league)
                | Q(teams__league_id__in=self.league)
                | Q(for_referee=True, sport__in=sports)
            )
        if self.category:
            qs = qs.filter(item_kind__in=self.category)
        if self.mail_type:  # any of the row's types matches
            qs = qs.filter(
                Q(kind__in=self.mail_type)
                | reduce(or_, (Q(types__has_tag=t) for t in sorted(self.mail_type)))
            )
        if self.status:
            qs = qs.filter(status__in=self.status)
        if self.channel:
            qs = qs.filter(channel__in=self.channel)
        if self.q:
            qs = qs.filter(Q(to_email__icontains=self.q) | Q(subject__icontains=self.q))
        if self.days:
            qs = qs.alias(
                outgoing_when=Case(
                    When(
                        status__in=[Status.QUEUED, Status.SENDING],
                        then=Coalesce("send_after", "created_at"),
                    ),
                    default=Coalesce("sent_at", "created_at"),
                )
            )
            spans = []
            for day in sorted(self.days):
                start = datetime.datetime.combine(day, datetime.time.min, tzinfo=self.tz)
                end = datetime.datetime.combine(
                    day + datetime.timedelta(days=1), datetime.time.min, tzinfo=self.tz
                )
                spans.append(Q(outgoing_when__gte=start, outgoing_when__lt=end))
            qs = qs.filter(reduce(or_, spans))
        return qs.distinct()

    def keeps(self, row: upcoming.MailRow) -> bool:
        """The same filters for a row that is not stored (a held notice, a reminder)."""
        if self.team and not row.team_ids & self.team:
            return False
        if self.league and not row.league_ids & self.league:
            return False
        if self.category and row.category not in self.category:
            return False
        if self.mail_type and not set(row.mail_types or [row.mail_type]) & self.mail_type:
            return False
        if self.status and row.status not in self.status:
            return False
        if self.channel and row.channel not in self.channel:
            return False
        if self.q:
            needle = self.q.lower()
            if needle not in row.subject.lower() and not any(needle in a.lower() for a in row.to):
                return False
        return True

    def keeps_day(self, row: upcoming.MailRow) -> bool:
        return not self.days or row.when.astimezone(self.tz).date() in self.days


class OutgoingMailsView(_OutgoingScope, TemplateView):
    template_name = "mail/outgoing.html"

    def _teams_by_league(self):
        """``[(league, [team, ...])]`` of the teams the caller may see, in league order."""
        grouped = {}
        for team in (
            self.mail_teams()
            .select_related("league")
            .order_by("league__order", "league__name", "name")
        ):
            grouped.setdefault(team.league, []).append(team)
        return list(grouped.items())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        now = timezone.now()
        tz = tournament_tz(self.tournament)
        f = Filters(self.request.GET, tz, now, self.mail_leagues())
        scoped = self.scoped_emails()

        waiting = f.stored(scoped.filter(status__in=[Status.QUEUED, Status.SENDING])).order_by(
            "send_after", "id"
        )
        gone = f.stored(scoped.exclude(status__in=[Status.QUEUED, Status.SENDING]))
        if not f.earlier and not f.days:
            gone = gone.filter(
                Q(sent_at__gte=f.today_start)
                | Q(sent_at__isnull=True, created_at__gte=f.today_start)
            )
        load = ("team",), ("teams__league",)
        waiting = waiting.select_related(*load[0]).prefetch_related(*load[1])
        gone = (
            gone.order_by("-created_at", "-id").select_related(*load[0]).prefetch_related(*load[1])
        )
        shown = list(gone[: LOG_LIMIT + 1])
        truncated = len(shown) > LOG_LIMIT
        rows = upcoming.stored_rows(waiting, now, tz) + upcoming.stored_rows(
            shown[:LOG_LIMIT], now, tz
        )
        openable = set(
            scoped.filter(pk__in=[r.pk for r in rows if r.pk and not r.future]).values_list(
                "pk", flat=True
            )
        )
        for row in rows:
            row.can_open = bool(row.pk) and not row.future and row.pk in openable

        mailings = self.scoped_mailings(upcoming.scheduled_mailings(self.tournament))
        for row in upcoming.mailing_rows(mailings, tz):
            if f.keeps(row):
                rows.append(row)
        for row in upcoming.planned_rows(
            self.tournament,
            now,
            tz,
            horizon_all=f.show_all,
            may_see_recipient=self.may_see_recipient,
        ):
            if f.keeps(row):
                rows.append(row)
        rows = [r for r in rows if f.keeps_day(r)]
        # Stored rows were limited and scoped in SQL; the rest above in Python.
        ordered = upcoming.sort_rows(rows)
        future = [r for r in ordered if r.future]
        past = [r for r in ordered if not r.future]
        categories = {
            c for c in scoped.exclude(item_kind="").values_list("item_kind", flat=True).distinct()
        } | {r.category for r in future if r.category}
        conf = NotificationSettings.objects.filter(tournament=self.tournament).first()
        ctx.update(
            future=future,
            past=past,
            truncated=truncated,
            limit=LOG_LIMIT,
            now=now,
            f=f,
            pick={
                "teams": team_groups(self._teams_by_league()),
                "leagues": league_options(self.mail_leagues().order_by("order", "name")),
                "categories": sorted((c, upcoming.category_label(c)) for c in categories),
                "types": list(OutboundEmail.Kind.choices),
                "statuses": list(OutboundEmail.Status.choices),
                "channels": list(CHANNELS.items()),
            },
            selected={
                "team": sorted(f.team),
                "league": sorted(f.league),
                "category": sorted(f.category),
                "type": sorted(f.mail_type),
                "status": sorted(f.status),
                "channel": sorted(f.channel),
            },
            notifications_off=conf is None or not conf.enabled,
            tz_name=str(tz),
            can_act=True,
        )
        return ctx


# --- Send now / Don't send ---------------------------------------------------------------------


class OutgoingMailActionView(TournamentLockedPostMixin, _OutgoingScope, View):
    """GET: the confirmation that names what changes. POST: do it, with an audit entry."""

    template_name = "mail/outgoing_confirm.html"

    ACTIONS = ("send_now", "dont_send", "rewrite_links")

    def resolve(self, request):
        """``(kind, obj_or_email, text)`` for the row, or ``None`` when it is not the caller's
        or not waiting any more."""
        key = request.GET.get("row") or request.POST.get("row") or ""
        if (request.GET.get("do") or request.POST.get("do")) == "rewrite_links":
            waiting = self.scoped_emails().filter(status=Status.QUEUED)
            if key.startswith("mail-") and key[5:].isdigit():
                waiting = waiting.filter(pk=int(key[5:]))
            elif key != "all":
                return None
            old = settings.MAIL_TEST_BASE_URL
            rows = [m for m in waiting if old in (m.html_body + m.plain_body)]
            return ("links", rows)
        if key.startswith("mail-") and key[5:].isdigit():
            mail = self.scoped_emails().filter(pk=int(key[5:]), status=Status.QUEUED).first()
            return ("mail", mail) if mail else None
        if key.startswith("mailing-") and key[8:].isdigit():
            mailing = self.scoped_mailings(
                Mailing.objects.filter(
                    pk=int(key[8:]), tournament=self.tournament, status=Mailing.Status.SCHEDULED
                )
            ).first()
            return ("mailing", mailing) if mailing else None
        if key.startswith(("held-", "heldpush-")):
            prefix, _sep, email = key.partition("-")
            channel = CHANNEL_PUSH if prefix == "heldpush" else CHANNEL_EMAIL
            email = email.strip().lower()
            if not self.staff.everything:
                recipient = self.reach(channel).get(email)
                if recipient is None:
                    return None
                contact = self.mail_teams().filter(pk__in=recipient.team_ids).exists()
                referee = bool(recipient.referee_ids) and self.sees_referees()
                if not contact and not referee:
                    return None
            states = NotifiedItemState.objects.filter(
                tournament=self.tournament,
                email=email,
                channel=channel,
                pending_since__isnull=False,
            )
            return ("held", (email, list(states), channel)) if states else None
        return None

    def reach(self, channel, conf=None) -> dict:
        if channel == CHANNEL_PUSH:
            return push_audience(self.tournament)
        return audience(self.tournament, conf=conf)

    def new_base(self, request) -> str:
        return settings.PUBLIC_BASE_URL or request.build_absolute_uri("/").rstrip("/")

    def describe(self, kind, obj, action, request=None) -> dict:
        now = timezone.now()
        tz = tournament_tz(self.tournament)
        if kind == "links":
            count = len(obj)
            replace = (
                f"The links in {count} waiting message{'s' if count != 1 else ''} change from "
                f"{settings.MAIL_TEST_BASE_URL} to {self.new_base(request)}. Nothing is sent; "
                "message that already went out is not touched."
            )
            return {
                "subject": f"{count} waiting message{'s' if count != 1 else ''}",
                "replace": replace,
                "action": action,
                "title": "Rewrite links to this server",
                "button": "Rewrite links",
                "now": now,
            }
        if kind == "mail":
            who, subject = obj.to_email, obj.subject
            when = obj.send_after or obj.created_at
            replace = (
                f"'{subject}' to {who} is sent now instead of {fmt_when(when, tz)}."
                if action == "send_now"
                else f"'{subject}' to {who} is not sent, and stays in the list as not sent."
            )
        elif kind == "mailing":
            subject = obj.subject
            replace = (
                f"'{subject}' is sent now instead of {fmt_when(obj.send_at, tz)}: its "
                "recipients are worked out now."
                if action == "send_now"
                else f"'{subject}' goes to Drafts and is not sent {fmt_when(obj.send_at, tz)}."
            )
            if action == "dont_send":
                return {
                    "subject": subject,
                    "replace": replace,
                    "action": action,
                    "title": "Hold back",
                    "button": "Hold back",
                    "now": now,
                }
        else:
            email, states, _channel = obj
            subject = f"Schedule changes for {self.tournament.name}"
            titles = ", ".join(sorted({s.title for s in states}))
            replace = (
                f"The collected changes ({titles}) go to {email} now instead of when the "
                "batching window ends."
                if action == "send_now"
                else f"{email} is never told about these changes ({titles}); later changes "
                "are still sent."
            )
        return {
            "subject": subject,
            "replace": replace,
            "action": action,
            "title": "Send now" if action == "send_now" else "Don't send",
            "button": "Send now" if action == "send_now" else "Don't send",
            "now": now,
        }

    def _action(self, request):
        action = request.GET.get("do") or request.POST.get("do") or ""
        return action if action in self.ACTIONS else None

    def get(self, request, *args, **kwargs):
        action, found = self._action(request), self.resolve(request)
        if action is None or found is None:
            messages.error(request, "That message is not waiting any more.")
            return redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        ctx = self.describe(*found, action, request)
        ctx.update(tournament=self.tournament, row=request.GET.get("row"))
        return render(request, self.template_name, ctx)

    def post(self, request, *args, **kwargs):
        action, found = self._action(request), self.resolve(request)
        back = redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        if action is None or found is None:
            messages.error(request, "That message is not waiting any more; nothing was changed.")
            return back
        kind, obj = found
        done = {
            "mail": self._mail,
            "mailing": self._mailing,
            "held": self._held,
            "links": self._links,
        }[kind](request, obj, action)
        if done:
            messages.success(request, done)
        else:
            messages.error(request, "That message changed meanwhile; nothing was changed.")
        return back

    # Each returns the message to show, or "" when the row was no longer in the state.

    def _mail(self, request, mail, action):
        now = timezone.now()
        with transaction.atomic():
            if action == "send_now":
                new = {"send_after": now, "reason": "Sent now by " + request.user.email}
            else:
                new = {"status": Status.DROPPED, "reason": f"Dropped by {request.user.email}."}
                if mail.reached_a_phone:
                    new = end(mail, Status.DROPPED, new["reason"])
            # By hand: the send log is audit-scoped but not auditlog-registered.
            changes = {name: [str(getattr(mail, name)), str(value)] for name, value in new.items()}
            if not OutboundEmail.objects.filter(pk=mail.pk, status=Status.QUEUED).update(**new):
                return ""
            for name, value in new.items():
                setattr(mail, name, value)
            log_change(mail, action=1, actor=request.user, changes=changes)
        if action == "send_now":
            return "Queued to go out on the next pass (within a minute)."
        return "Dropped: it will not be sent."

    def _links(self, request, rows, action):
        old, new = settings.MAIL_TEST_BASE_URL, self.new_base(request)
        count = 0
        for mail in rows:
            with transaction.atomic():
                fields = {
                    "html_body": mail.html_body.replace(old, new),
                    "plain_body": mail.plain_body.replace(old, new),
                    "click_map": {
                        k: v.replace(old, new) if isinstance(v, str) else v
                        for k, v in (mail.click_map or {}).items()
                    },
                }
                if OutboundEmail.objects.filter(pk=mail.pk, status=Status.QUEUED).update(**fields):
                    count += 1
                    log_change(mail, action=1, actor=request.user, changes={"links": [old, new]})
        return f"Links rewritten to {new} in {count} waiting message{'s' if count != 1 else ''}."

    def _mailing(self, request, mailing, action):
        if action == "dont_send":
            return "Held back: it is in Drafts." if mailing.hold(actor=request.user) else ""
        created = _expand(mailing, timezone.now())
        return "Queued to go out on the next pass (within a minute)." if created is not None else ""

    def _held(self, request, held, action):
        email, states, channel = held
        now = timezone.now()
        conf = NotificationSettings.objects.get(tournament=self.tournament)
        if action == "send_now":
            window = datetime.timedelta(minutes=conf.batch_minutes + 1)
            NotifiedItemState.objects.filter(pk__in=[s.pk for s in states]).update(
                pending_since=now - window
            )
            plans = plan_tournament(self.tournament, now, only_email=email, channel=channel)
            for plan in plans:
                for notice in plan.deliveries:
                    if notice.pk is not None and OutboundEmail.Kind.CHANGE in notice.types:
                        self._mail(request, notice, "send_now")
            return "Queued to go out on the next pass (within a minute)."
        # Don't send: the record is a dropped row, so it shows in the list and the audit trail.
        count = len(states)
        recipient = self.reach(channel, conf).get(email)
        teams = list(
            Team.objects.filter(pk__in=recipient.all_team_ids if recipient else ()).select_related(
                "league"
            )
        )
        for_referee = bool(recipient and recipient.referee_ids)
        sport, team_name = OutboundEmail.sport_and_name(teams, for_referee=for_referee)
        recipient_sports = {
            team.league.league_type: True
            for team in teams
            if recipient and team.pk in recipient.team_ids
        }
        with transaction.atomic():
            row = OutboundEmail.objects.create(
                tournament=self.tournament,
                channel=channel,
                to_email=email,
                kind=OutboundEmail.Kind.CHANGE,
                subject=f"Schedule changes for {self.tournament.name} ({count} item"
                f"{'s' if count > 1 else ''})",
                status=Status.DROPPED,
                reason=f"Dropped by {request.user.email}.",
                team=teams[0] if len(teams) == 1 else None,
                sport=sport,
                team_name=team_name,
                for_referee=for_referee,
                payload={
                    "lines": [s.title for s in states],
                    "recipient_sports": recipient_sports,
                    "follow_origin": bool(recipient and recipient.follow_team_ids),
                },
            )
            row.teams.set(teams)
            # The person is not told on the other channel either.
            elsewhere = NotifiedItemState.objects.filter(
                tournament=self.tournament,
                email__iexact=email,
                item_key__in=[s.item_key for s in states],
                pending_since__isnull=False,
            ).exclude(pk__in=[s.pk for s in states])
            for state in [*states, *elsewhere]:
                if state.current_fp is None:
                    state.delete()
                else:
                    NotifiedItemState.objects.filter(pk=state.pk).update(
                        notified_fp=state.current_fp, pending_since=None
                    )
            log_change(
                row,
                action=0,
                actor=request.user,
                changes={"status": ["None", Status.DROPPED], "to_email": ["None", email]},
            )
        return "Dropped: they will not be told about these changes."


class OutgoingRedirectView(_MailScopeMixin, View):
    """The two old log pages, which are gone: their URLs open Outgoing mails."""

    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        url = reverse("tournament:mail_outgoing", kwargs={"slug": self.tournament.slug})
        # The old sent-mail log called the mail type ``kind``; here it is ``type``.
        params = request.GET.copy()
        if "kind" in params:
            params.setlist("type", [*params.getlist("type"), *params.pop("kind")])
        query = params.urlencode()
        return redirect(f"{url}?{query}" if query else url)


# --- Drafts --------------------------------------------------------------------------------------


class MailDraftsView(_OutgoingScope, TemplateView):
    """Mail -> Drafts: composed mail that is saved but not queued. Hosts see every draft of the
    tournament, a committee its own. Open puts it back into the editor; Delete asks first."""

    template_name = "mail/drafts.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        drafts = self.scoped_mailings(
            Mailing.objects.filter(tournament=self.tournament, status=Mailing.Status.DRAFT)
        ).select_related("created_by")
        ctx.update(
            drafts=drafts.order_by("-updated_at", "-id"),
            tz_name=str(tournament_tz(self.tournament)),
        )
        return ctx


class MailDraftDeleteView(TournamentLockedPostMixin, _OutgoingScope, View):
    """GET: the red confirmation. POST: delete the draft (it was never sent)."""

    template_name = "mail/draft_delete.html"

    def draft(self):
        return self.scoped_mailings(
            Mailing.objects.filter(
                pk=self.kwargs["pk"], tournament=self.tournament, status=Mailing.Status.DRAFT
            )
        ).first()

    def get(self, request, *args, **kwargs):
        draft = self.draft()
        if draft is None:
            messages.error(request, "That draft does not exist any more.")
            return redirect("tournament:mail_drafts", slug=self.tournament.slug)
        return render(request, self.template_name, {"tournament": self.tournament, "draft": draft})

    def post(self, request, *args, **kwargs):
        draft = self.draft()
        if draft is not None:
            subject = draft.subject
            draft.delete()  # audited: the Activity page shows who deleted it
            messages.success(request, f"Deleted the draft '{subject}'.")
        else:
            messages.error(request, "That draft does not exist any more; nothing was deleted.")
        return redirect("tournament:mail_drafts", slug=self.tournament.slug)
