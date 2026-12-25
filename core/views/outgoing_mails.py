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

from django.contrib import messages
from django.db.models import Case, Q, When
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pks
from core.mail.models import Mailing, OutboundEmail
from core.mail.recipients import People
from core.mail.views import _MailScopeMixin
from core.models import League, NotificationSettings, tournament_tz
from core.notifications import upcoming, waiting
from core.web.picklists import league_options, team_groups

LOG_LIMIT = 300
Status = OutboundEmail.Status


def _ints(values) -> set[int]:
    return set(parse_pks(values))


class _OutgoingScope(_MailScopeMixin):
    """What the caller may see: stored mail through ``mail_emails`` (hosts all; a committee
    its sports' teams, plus referee mail with ``referees.manage``); mail still to come that is
    not stored yet through the same teams."""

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

    def __init__(self, get, tz: ZoneInfo, now):
        self.team = _ints(get.getlist("team"))
        self.league = _ints(get.getlist("league"))
        self.category = {c for c in get.getlist("category") if c}
        self.mail_type = {t for t in get.getlist("type") if t in OutboundEmail.Kind.values}
        self.status = {s for s in get.getlist("status") if s in OutboundEmail.Status.values}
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
            or self.q
            or self.days
        )

    def stored(self, qs):
        if self.team:
            qs = qs.filter(Q(team_id__in=self.team) | Q(teams__in=self.team))
        if self.league:
            sports = set(
                League.objects.filter(pk__in=self.league).values_list("league_type", flat=True)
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
        if self.mail_type and not set(row.mail_types) & self.mail_type:
            return False
        if self.status and row.status not in self.status:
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
        f = Filters(self.request.GET, tz, now)
        scoped = self.mail_emails()

        coming = f.stored(scoped.filter(status__in=[Status.QUEUED, Status.SENDING])).order_by(
            "send_after", "id"
        )
        gone = f.stored(scoped.exclude(status__in=[Status.QUEUED, Status.SENDING]))
        if not f.earlier and not f.days:
            gone = gone.filter(
                Q(sent_at__gte=f.today_start)
                | Q(sent_at__isnull=True, created_at__gte=f.today_start)
            )
        load = ("team",), ("teams__league",)
        coming = coming.select_related(*load[0]).prefetch_related(*load[1])
        gone = (
            gone.order_by("-created_at", "-id").select_related(*load[0]).prefetch_related(*load[1])
        )
        shown = list(gone[: LOG_LIMIT + 1])
        truncated = len(shown) > LOG_LIMIT
        rows = upcoming.stored_rows(coming, now, tz) + upcoming.stored_rows(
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
        for row in upcoming.mailing_rows(self.tournament, mailings, tz):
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
            },
            selected={
                "team": sorted(f.team),
                "league": sorted(f.league),
                "category": sorted(f.category),
                "type": sorted(f.mail_type),
                "status": sorted(f.status),
            },
            notifications_off=conf is None or not conf.enabled,
            tz_name=str(tz),
        )
        return ctx


# --- Send now / Don't send ---------------------------------------------------------------------


class OutgoingMailActionView(TournamentLockedPostMixin, _OutgoingScope, View):
    """GET: the confirmation that names what changes. POST: do it."""

    ACTIONS = ("send_now", "dont_send")

    def _asked(self, name) -> str:
        return self.request.GET.get(name) or self.request.POST.get(name) or ""

    def resolve(self):
        """``(action, row)`` with the row of ``core.notifications.waiting``; None for an unknown
        action and for a row that is not the caller's or not waiting any more."""
        kind, _, ident = self._asked("row").partition("-")
        action, find = self._asked("do"), waiting.KINDS.get(kind)
        row = find.find(self, ident) if find and action in self.ACTIONS else None
        return (action, row) if row else None

    def get(self, request, *args, **kwargs):
        found = self.resolve()
        if found is None:
            messages.error(request, "That message is not waiting any more.")
            return redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        action, row = found
        context = {
            "tournament": self.tournament,
            "row": request.GET.get("row"),
            "action": action,
            "label": "Send now" if action == "send_now" else row.dont_label,
            "subject": row.subject,
            "effect": row.effects(tournament_tz(self.tournament))[action],
        }
        return render(request, "mail/outgoing_confirm.html", context)

    def locked_post(self, request, *args, **kwargs):
        found = self.resolve()
        if found is None:
            messages.error(request, "That message is not waiting any more; nothing was changed.")
        else:
            action, row = found
            messages.add_message(request, *getattr(row, action)(request.user))
        return redirect("tournament:mail_outgoing", slug=self.tournament.slug)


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
        people = People(self.tournament)
        ctx.update(
            drafts=[(draft, draft.who(people)) for draft in drafts.order_by("-updated_at", "-id")],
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

    def locked_post(self, request, *args, **kwargs):
        draft = self.draft()
        if draft is not None:
            subject = draft.subject
            draft.delete()  # audited: the Activity page shows who deleted it
            messages.success(request, f"Deleted the draft '{subject}'.")
        else:
            messages.error(request, "That draft does not exist any more; nothing was deleted.")
        return redirect("tournament:mail_drafts", slug=self.tournament.slug)
