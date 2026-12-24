"""Notification pages: settings, a person's own switch, and the token-gated manage page."""

from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView, UpdateView
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit

from core import sending_switch
from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.concurrency import FORM_STALE, posted_token_matches
from core.ids import parse_pk
from core.mail.views import _MailScopeMixin
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    LoginRequiredVisibleMixin,
    PublicOrMemberMixin,
    archived_response,
)
from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifierStatus,
    OutboundEmail,
    ReminderRule,
    Team,
    TeamFollow,
    tournament_tz,
)
from core.notifications import optin as optins
from core.notifications import reminders
from core.notifications.audience import (
    audience,
    enable_counts,
    extra_scopes,
    follows_on,
    has_extra_role,
)
from core.notifications.forms import NotificationSettingsForm
from core.notifications.preview import Preview, preview
from core.people.models import Person
from core.ratelimit import client_ip
from core.roles import Cap
from core.teams.contacts import linked_teams
from core.web.crud import FormPageMixin

CONFIRM_FIELD = "confirm_enable"
DUE_FIELD = "confirm_due"


class NotificationSettingsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, FormPageMixin, UpdateView
):
    """The row is created by the first POST; a GET shows defaults and writes nothing."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = NotificationSettingsForm
    template_name = "notifications/settings.html"
    submit_label = "Save"

    def get_object(self, queryset=None):
        return NotificationSettings.for_tournament(self.tournament)

    def get_form_title(self):
        return "Notifications"

    def get_cancel_url(self):
        return self.url("tournament:dashboard")

    def get_success_url(self):
        return self.url("tournament:notification_settings")

    def form_valid(self, form):
        conf = form.instance
        conf.tournament = self.tournament
        post = self.request.POST
        turning_on = conf.enabled and "enabled" in form.changed_data
        # Switching on "email referees who haven't activated yet" mails people too (D-W2b-1):
        # the same count-confirm page, with how many referees it reaches.
        referees_on = (
            conf.enabled
            and conf.email_unactivated_referees
            and (turning_on or "email_unactivated_referees" in form.changed_data)
        )
        counts = None
        if turning_on or referees_on:
            counts = enable_counts(self.tournament, conf=conf)
            counts["unactivated"] = (
                len(optins.new_unactivated_referee_emails(self.tournament)) if referees_on else 0
            )
            counts["only_referees"] = not turning_on and bool(counts["unactivated"])
            counts["token"] = (
                counts["addresses"] + counts["unactivated"] if turning_on else counts["unactivated"]
            )
        # Mail that would go out at once because of this save (S17 a, MAIL-25 a, MAIL-26 b).
        ahead = preview(self.tournament, conf) if conf.enabled else Preview()
        # Switching on mails people, and a change can make mail due now: show who and what
        # first (every mass mail is confirmed). Both are re-read here, so a stale confirm is
        # shown again.
        need_enable = (
            counts is not None
            and (turning_on or counts["unactivated"])
            and post.get(CONFIRM_FIELD) != str(counts["token"])
        )
        need_due = bool(ahead) and post.get(DUE_FIELD) != str(len(ahead.due_now))
        if need_enable or need_due:
            return render(
                self.request,
                "notifications/settings_confirm.html",
                {
                    **self.get_context_data(form=form),
                    "counts": counts,
                    "turning_on": turning_on,
                    "ahead": ahead,
                    "queued_after_save": conf.enabled and conf.reminders_enabled,
                    "base_url_missing": not settings.PUBLIC_BASE_URL,
                    "confirm_field": CONFIRM_FIELD,
                    "due_field": DUE_FIELD,
                    "hidden_fields": [
                        (key, value)
                        for key, values in post.lists()
                        if key not in ("csrfmiddlewaretoken", CONFIRM_FIELD, DUE_FIELD)
                        for value in values
                    ],
                },
            )
        if turning_on:
            conf.enabled_at = timezone.now()
            conf.enabled_by = self.request.user
        response = super().form_valid(form)
        if turning_on:
            optins.queue_pending_welcomes(self.tournament)
        if referees_on:
            added = optins.enroll_unactivated_referees(
                self.tournament, recorded_by=self.request.user
            )
            if added:
                messages.info(
                    self.request,
                    f"{added} referee{'s' if added != 1 else ''} without an account yet will get "
                    "a welcome message and then the schedule emails.",
                )
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = NotifierStatus.current()
        ctx["notifier"] = status
        ctx["notifier_stale"] = status is None or status.is_stale()
        ctx["notifier_age"] = status.age_seconds() if status else None
        ctx["sending_on"] = sending_switch.sends_mail()
        ctx.update(reminder_context(self.tournament))
        return ctx


def _safe_next(request, fallback: str) -> str:
    target = request.POST.get("next", "")
    ok = url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()})
    return target if target and ok else fallback


class WelcomeEmailView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    """The host's manual "Send welcome email": one contact (``?optin=``) or everyone not yet
    sent. The page lists the recipients and asks for a confirmation in the page itself."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "notifications/welcome.html"

    def _chosen(self):
        raw = self.request.POST.get("optin") or self.request.GET.get("optin") or ""
        pk = parse_pk(raw)
        return {pk} if pk is not None else None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        chosen = self._chosen()
        rows = optins.welcome_candidates(self.tournament)
        conf = NotificationSettings.objects.filter(tournament=self.tournament).first()
        todo = [o for o, sent in rows if not sent and (chosen is None or o.pk in chosen)]
        ctx.update(
            rows=rows,
            todo=todo,
            optin=next(iter(chosen)) if chosen else "",
            enabled=bool(conf and conf.enabled),
            published=optins.has_published_anything(self.tournament.pk),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        conf = NotificationSettings.objects.filter(tournament=self.tournament, enabled=True)
        if not conf.exists():
            messages.error(request, "Switch notifications on first: nobody is messaged while off.")
            return redirect(self.url("tournament:notification_welcome"))
        if request.POST.get("confirm") != "1":
            # First step: show who gets it, then ask (every mass mail is confirmed).
            return render(
                request,
                self.template_name,
                {**self.get_context_data(**kwargs), "confirming": True},
            )
        chosen = self._chosen()
        with audit_context(actor=request.user):
            count = optins.send_welcomes(self.tournament, chosen)
        messages.success(request, f"Queued {count} welcome email{'s' if count != 1 else ''}.")
        return redirect(self.url("tournament:notification_welcome"))


class MyNotificationsView(TournamentLockedPostMixin, LoginRequiredVisibleMixin, View):
    """POST only: the caller switches their own schedule emails on or off.

    Only for a contact of a team here or a referee linked to this tournament, and only for
    their own login address; anything else is a 403.
    """

    http_method_names = ["post"]

    required_role = "a team contact, referee or staff member of this tournament"

    def has_required_role(self, user, tournament) -> bool:
        return (
            linked_teams(user).filter(league__tournament=tournament).exists()
            or tournament.referees.filter(
                person__user=user, person__status=Person.Status.APPROVED, active=True
            ).exists()
            or has_extra_role(user, tournament)
        )

    def post(self, request, *args, **kwargs):
        posted = (request.POST.get("email") or "").strip().lower()
        if posted and posted != request.user.email.lower():
            raise PermissionDenied("You can only change your own notifications.")
        if request.POST.get("action") == "off":
            existing = NotificationOptIn.objects.filter(
                tournament=self.tournament, email__iexact=request.user.email, channel="email"
            ).first()
            if existing is not None:
                optins.opt_out(existing)
        else:
            optins.record_optin(
                self.tournament, request.user.email, source=NotificationOptIn.Source.SELF
            )
        return redirect(_safe_next(request, self.url("tournament:dashboard")))


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(never_cache, name="dispatch")
class NotifyManageView(View):
    """``/notify/<token>/``: what one address receives; the token is the only credential.

    The page shows nothing about anyone else. A POST body ``List-Unsubscribe=One-Click``
    is the RFC 8058 one-click opt-out (hence csrf_exempt: the token is the authority).
    Opting out works on archived tournaments; switching things back on there is refused.
    """

    template_name = "notifications/manage.html"

    def _optin(self, token):
        return (
            NotificationOptIn.objects.select_related("tournament")
            .filter(manage_token=token)
            .first()
        )

    def get(self, request, token):
        optin = self._optin(token)
        if optin is None:
            return render(request, self.template_name, {"unknown": True})
        return render(request, self.template_name, {"optin": optin, "tournament": optin.tournament})

    @method_decorator(ratelimit(key=client_ip, rate="30/h", method="POST", block=False))
    def post(self, request, token):
        optin = self._optin(token)
        if getattr(request, "limited", False):
            return render(request, self.template_name, {"limited": True}, status=429)
        if optin is None:
            return render(request, self.template_name, {"unknown": True})
        body = request.POST
        archived = optin.tournament.is_archived
        with audit_context(additional_data={"via": "manage_link"}):
            if body.get("List-Unsubscribe") == "One-Click" or body.get("action") == "optout":
                optins.opt_out(optin)
            else:
                reminders, changes = bool(body.get("reminders")), bool(body.get("changes"))
                switching_on = (
                    not optin.active
                    or (reminders and not optin.reminders)
                    or (changes and not optin.changes)
                )
                if archived and switching_on:
                    return render(
                        request,
                        self.template_name,
                        {"optin": optin, "tournament": optin.tournament, "archived_refused": True},
                        status=423,
                    )
                if not reminders and not changes:
                    optins.opt_out(optin)
                else:
                    optin.reminders, optin.changes = reminders, changes
                    if not optin.active:  # they chose to switch it back on themselves
                        optins.forget_pending(optin)
                        optin.opted_out_at = None
                        optin.opted_in_at = timezone.now()
                        optin.source = NotificationOptIn.Source.SELF
                        optin.recorded_by = None
                    optin.save()
        if body.get("List-Unsubscribe") == "One-Click":
            return HttpResponse("Unsubscribed.", content_type="text/plain")
        optin.refresh_from_db()
        return render(
            request,
            self.template_name,
            {"optin": optin, "tournament": optin.tournament, "saved": True},
        )


class _NotificationScopeMixin(_MailScopeMixin):
    """Who may read which deliveries: hosts all; a committee the deliveries about teams of
    leagues it holds ``mail.send`` in, plus referee deliveries with ``referees.manage`` in
    soccer. Addresses of visitors who follow a team are for hosts only."""

    def visible_deliveries(self):
        return self.detail_emails().filter(kind__in=OutboundEmail.NOTIFICATION_KINDS)


def _with_local_start(fp, tz):
    """A tracked item's fingerprint with its start, stored as an ISO instant, written in the
    tournament's zone (``Sat 14 Mar 14:20 CET``)."""
    from core.notifications.planner import fmt_when

    if not fp:
        return fp
    return {**fp, "start": fmt_when(fp["start"], tz) if fp.get("start") else ""}


class NotificationLookupView(_NotificationScopeMixin, TemplateView):
    """ "Why wasn't I notified?" for one address, answered by the planner's own dry run."""

    template_name = "notifications/lookup.html"

    def _row_in_scope(self, state, visible_teams: set[int]) -> bool:
        """A tracked item shows to a committee only through its own sport: a team item of a
        league it may mail (to the whole team, or only its contacts of one kind), a referee item
        with ``referees.manage``."""
        scope = (state.current_fp or state.notified_fp or {}).get("_scope") or ()
        if len(scope) != 2:
            return False
        kind, pk = scope
        if kind == "team" or kind.startswith("team_"):
            return pk in visible_teams
        return kind == "referee" and self.sees_referees()

    def get_context_data(self, **kwargs):
        from core.notifications.planner import plan_tournament

        ctx = super().get_context_data(**kwargs)
        email = (self.request.GET.get("email") or "").strip().lower()
        ctx["email"] = email
        ctx["notifier"] = NotifierStatus.current()
        ctx["notifier_stale"] = ctx["notifier"] is None or ctx["notifier"].is_stale()
        ctx["sending_on"] = sending_switch.sends_mail()
        conf = NotificationSettings.objects.filter(tournament=self.tournament).first()
        ctx["conf"] = conf
        if not email:
            return ctx
        teams = self.mail_teams().filter(contacts__email__iexact=email).distinct()
        referees = (
            self.tournament.referees.filter(active=True).filter(
                Q(person__user__email__iexact=email)
                | (
                    (Q(person__user__isnull=True) | Q(person__user__email=""))
                    & Q(person__email__iexact=email)
                )
            )
            if self.sees_referees()
            else []
        )
        follows = (
            TeamFollow.objects.filter(
                tournament=self.tournament,
                email__iexact=email,
                confirmed_at__isnull=False,
                unsubscribed_at__isnull=True,
            )
            .select_related("team")
            .order_by("pk")
            if self.staff.everything
            else []
        )
        recipient = (
            audience(self.tournament, conf=conf).get(email) if self.staff.everything else None
        )
        seats = extra_scopes(self.tournament, email) if self.staff.everything else set()
        can_view_consent = self.staff.everything or bool(teams) or bool(referees)
        optin = None
        if can_view_consent:
            optin = NotificationOptIn.objects.filter(
                tournament=self.tournament, email__iexact=email, channel="email"
            ).first()
        reasons = []
        if conf is None or not conf.enabled:
            reasons.append("Notifications are switched off for this tournament.")
        if not teams and not referees and not follows and not seats:
            reasons.append(
                "This address is not a team contact, an active referee sign-in or a staff or "
                "volunteer account in this tournament (a removed contact or inactive referee "
                "stops getting messages)."
                if self.staff.everything
                else "This address is not a team contact or referee in your part of the "
                "tournament. It may have another role that only a host can look up."
            )
        if (
            follows
            and conf is not None
            and conf.enabled
            and not conf.public_follow_enabled
            and recipient is None
        ):
            reasons.append("Public team following is switched off for this tournament.")
        if can_view_consent and optin is None and not follows:
            reasons.append("They have not opted in: nobody recorded their consent.")
        elif optin is not None and not optin.active and not follows:
            opted_out = timezone.localtime(optin.opted_out_at, tournament_tz(self.tournament))
            reasons.append(f"They opted out on {opted_out.day} {opted_out:%b %Y %H:%M %Z}.")
        rows, held = [], ""
        if not reasons:
            plans = plan_tournament(self.tournament, timezone.now(), only_email=email, dry_run=True)
            visible_teams = (
                None
                if self.staff.everything
                else set(self.mail_teams().values_list("pk", flat=True))
            )
            tz = tournament_tz(self.tournament)
            for plan in plans:
                held = plan.held
                for state in plan.save:
                    if visible_teams is not None and not self._row_in_scope(state, visible_teams):
                        continue
                    rows.append(
                        {
                            "title": state.title,
                            "told": _with_local_start(state.notified_fp, tz),
                            "now": _with_local_start(state.current_fp, tz),
                            "pending": state.pending_since,
                            "note": plan.notes.get(state.item_key, ""),
                        }
                    )
        ctx.update(
            teams=teams,
            referees=referees,
            follows=follows,
            staff_account=any(kind == "user" for kind, _ in seats),
            optin=optin,
            preferences=recipient.optin if recipient else optin,
            can_view_consent=can_view_consent,
            reasons=reasons,
            rows=rows,
            held=held,
            deliveries=self.visible_deliveries().filter(to_email__iexact=email)[:20],
        )
        return ctx


# --- public follow ----------------------------------------------------------------------------

FOLLOW_NEUTRAL = (
    "If this address can receive e-mail, we have sent it a confirmation link. "
    "Following starts once you open it."
)


def _address_key(_group, request):
    from core.views.auth import _rate_limit_email_key

    return _rate_limit_email_key(_group, request)


class TeamFollowView(PublicOrMemberMixin, LeagueScopedMixin, View):
    """POST on the public team schedule: follow a team by email (double opt-in).

    The answer never says whether the address is already subscribed, whether a limit was hit
    or whether mail was sent. Limits: 10 per hour per client, 3 per day per address,
    ``FOLLOW_EMAILS_PER_HOUR`` confirmations site-wide. The write runs under the tournament
    lock, so an archive that lands first refuses it.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        back = self.url("tournament:team_schedule", team_pk=team.pk)
        if not follows_on(self.tournament):  # off: same answer, nothing happens
            messages.info(request, FOLLOW_NEUTRAL)
            return redirect(back)
        if request.user.is_authenticated and "email" not in request.POST:
            return self._account_follow(team, request) or redirect(back)
        email = (request.POST.get("email") or "").strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, "Enter a valid email address.")
            return redirect(back)
        by_ip = is_ratelimited(
            request, group="follow-ip", key=client_ip, rate="10/h", increment=True
        )
        by_address = is_ratelimited(
            request, group="follow-address", key=_address_key, rate="3/d", increment=True
        )
        site_spent = (
            OutboundEmail.objects.filter(
                kind=OutboundEmail.Kind.FOLLOW_CONFIRM,
                created_at__gt=timezone.now() - timedelta(hours=1),
            ).count()
            >= settings.FOLLOW_EMAILS_PER_HOUR
        )
        if not (by_ip or by_address or site_spent):
            self._queue_confirmation(team, email)
        messages.info(request, FOLLOW_NEUTRAL)
        return redirect(back)

    def _account_follow(self, team, request):
        """A signed-in person follows (or stops following) with their account address.

        Signing in proved the address, so the click is the consent: no confirmation mail.
        Returns the archived answer when an archive landed first, else None.
        """
        email = (request.user.email or "").strip().lower()
        if not email:
            messages.error(request, "Your account has no email address.")
            return
        stop = request.POST.get("action") == "stop"
        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            follow = TeamFollow.objects.filter(team=team, email__iexact=email).first()
            if stop:
                if follow is not None and follow.unsubscribed_at is None:
                    follow.unsubscribed_at = timezone.now()
                    follow.record("unsubscribed by signed-in account")
                    follow.save()
                messages.info(request, f"You no longer get notifications for {team.name}.")
                return
            if follow is not None and follow.active:
                return
            was_reachable = email in audience(self.tournament)
            if follow is None:
                follow = TeamFollow(tournament=self.tournament, team=team, email=email)
            follow.unsubscribed_at = None
            follow.confirmed_at = timezone.now()
            follow.record("confirmed by signed-in account")
            follow.save()
            if not was_reachable:
                optins.forget_pending_for_address(self.tournament.pk, email)
        messages.success(request, f"You get notifications for {team.name}.")

    def _queue_confirmation(self, team, email):
        import secrets

        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived:
                return
            follow = TeamFollow.objects.filter(team=team, email__iexact=email).first()
            if follow is not None and follow.active:
                return  # already following: say nothing, send nothing
            if follow is None:
                follow = TeamFollow.objects.create(
                    tournament=self.tournament, team=team, email=email
                )
                follow.record("requested")
            else:
                # Consent is given again by the confirm click, not by whoever typed the
                # address: clear the old confirmation too (double opt-in).
                follow.unsubscribed_at = None
                follow.confirmed_at = None
                follow.record("requested again")
            follow.save()
            delivery = OutboundEmail.objects.create(
                tournament=self.tournament,
                to_email=email,
                kind=OutboundEmail.Kind.FOLLOW_CONFIRM,
                team=team,
                sport=team.league.league_type,
                team_name=team.name,
                send_after=timezone.now(),
                subject=f"Confirm: follow {team.name}",
                payload={
                    "heading": f"Follow {team.name}?",
                    "lines": [
                        f"Someone asked to follow {team.name} at {self.tournament.name} by email.",
                        "If that was you, confirm below and you will get reminders and "
                        "change notices about the team's schedule. If not, ignore this message.",
                    ],
                    "link_path": f"/notify/confirm/{follow.token}/",
                    "link_label": "Confirm following",
                    "why": "this address was entered on the team's public schedule page",
                },
                dedupe_key=f"fc:{follow.pk}:{secrets.token_hex(4)}",
            )
            delivery.teams.add(team)


@method_decorator(never_cache, name="dispatch")
class NotifyConfirmView(View):
    """``/notify/confirm/<token>/``: GET shows a button, POST confirms, so mail scanners that
    prefetch links cannot confirm for the person."""

    template_name = "notifications/confirm.html"

    def _follow(self, token):
        return TeamFollow.objects.select_related("team", "tournament").filter(token=token).first()

    def get(self, request, token):
        follow = self._follow(token)
        return render(request, self.template_name, {"follow": follow})

    @method_decorator(ratelimit(key=client_ip, rate="30/h", method="POST", block=False))
    def post(self, request, token):
        follow = self._follow(token)
        if getattr(request, "limited", False):
            return render(request, self.template_name, {"limited": True}, status=429)
        if follow is None:
            return render(request, self.template_name, {"follow": None})
        if follow.tournament.is_archived or not follows_on(follow.tournament):
            return render(
                request, self.template_name, {"follow": follow, "refused": True}, status=423
            )
        if follow.confirmed_at is None:  # an old link after unsubscribing must not re-subscribe
            was_reachable = follow.email.lower() in audience(follow.tournament)
            follow.confirmed_at = timezone.now()
            follow.record("confirmed")
            follow.save()
            if not was_reachable:
                optins.forget_pending_for_address(follow.tournament_id, follow.email)
        return render(request, self.template_name, {"follow": follow, "done": True})


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(never_cache, name="dispatch")
class NotifyFollowManageView(View):
    """``/notify/follow/<token>/``: stop following. Works without login; a POST body
    ``List-Unsubscribe=One-Click`` is the RFC 8058 one-click. Allowed on archived
    tournaments (withdrawing consent always is)."""

    template_name = "notifications/follow_manage.html"

    def _follow(self, token):
        return TeamFollow.objects.select_related("team", "tournament").filter(token=token).first()

    def get(self, request, token):
        return render(request, self.template_name, {"follow": self._follow(token)})

    @method_decorator(ratelimit(key=client_ip, rate="30/h", method="POST", block=False))
    def post(self, request, token):
        if getattr(request, "limited", False):
            return render(request, self.template_name, {"limited": True}, status=429)
        follow = self._follow(token)
        if follow is not None and follow.unsubscribed_at is None:
            follow.unsubscribed_at = timezone.now()
            follow.record("unsubscribed")
            follow.save()
        if request.POST.get("List-Unsubscribe") == "One-Click":
            return HttpResponse("Unsubscribed.", content_type="text/plain")
        return render(request, self.template_name, {"follow": follow, "done": True})


# -- the tournament's reminders (S16, S26) on ReminderRule rows -----------------------------
#
# The editor of step 5 kept as it was drawn: one block per category at the tournament level,
# the least a team may be sent (``minimum`` of the match rule) and fixed times of one-off
# events (an item rule ``event:<pk>`` with ``{"at": ...}`` entries). The Reminders step's level
# picker (P-S13b) replaces it.

#: The categories the editor shows, with their titles: ``(category, title, hint)``.
EDITOR_BLOCKS = (
    (reminders.BRIEFING, "Referee briefing", "before the briefing"),
    (reminders.SHIFT, "Referee shift", "before a shift starts"),
    (reminders.MATCH, "Team match", "before each match (a team can set its own)"),
)


def _tournament_rules(tournament) -> dict:
    """The tournament-level rule of each editor category: ``{category: ReminderRule}``."""
    return {
        rule.category: rule
        for rule in ReminderRule.objects.filter(
            tournament=tournament,
            category__in=[kind for kind, _title, _hint in EDITOR_BLOCKS],
            discipline="",
            league=None,
            team=None,
            item_key="",
        )
    }


def _event_rules(tournament) -> dict:
    """The item rules of events: ``{event pk (str): ReminderRule}``."""
    return {
        rule.item_key.split(":", 1)[1]: rule
        for rule in ReminderRule.objects.filter(
            tournament=tournament, item_key__startswith="event:"
        )
    }


def _befores(entries) -> list[int]:
    return reminders.Effective(entries or [], None, []).befores


def _fixed(entries) -> list:
    return reminders.Effective(entries or [], None, []).fixed_times


def _set_event_times(tournament, pk: str, times, rule, by) -> None:
    """Replace the fixed times of event ``pk``; its times before the start stay."""
    befores = _befores(rule.reminders) if rule is not None else []
    if not times and not befores:
        if rule is not None:
            rule.delete()
        return
    ReminderRule.objects.update_or_create(
        tournament=tournament,
        category="",
        discipline="",
        league=None,
        team=None,
        item_key=f"event:{pk}",
        defaults={"reminders": reminders.as_entries(befores, times), "set_by": by},
    )


class NotificationRemindersView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """POST: the several reminders per category (S16), the minimum set teams cannot go below
    (S26) and the fixed times of one-off events. ``action=defaults`` puts the suggested
    reminders back and drops the fixed times.

    Creates the settings row when there is none (notifications stay off until switched on on
    the settings page).
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        back = redirect(_safe_next(request, self.url("tournament:notification_settings")))
        saved = _tournament_rules(tournament)
        events = _event_rules(tournament)
        if not posted_token_matches(_reset_token(tournament, saved, events), request.POST):
            return render(
                request,
                "crud/conflict.html",
                {"error": FORM_STALE, "latest_url": back.url},
                status=409,
            )
        if request.POST.get("action") == "defaults":
            plan = reminder_defaults()
            message = "The default reminders are back."
        else:
            try:
                plan = plan_from_post(request.POST, tournament)
            except reminders.ReminderError as exc:
                messages.error(request, f"Nothing was saved. {exc}")
                return back
            message = "Reminders saved."
        with transaction.atomic():
            if not NotificationSettings.objects.filter(tournament=tournament).exists():
                NotificationSettings.objects.create(tournament=tournament)
            if request.POST.get("action") == "defaults":
                reminders.restore_suggested(tournament)
            else:
                for kind, _title, _hint in EDITOR_BLOCKS:
                    ReminderRule.objects.update_or_create(
                        tournament=tournament,
                        category=kind,
                        discipline="",
                        league=None,
                        team=None,
                        item_key="",
                        defaults={
                            "reminders": reminders.as_entries(plan["offsets"].get(kind, [])),
                            "minimum": reminders.as_entries(plan["minimum"].get(kind, [])),
                            "set_by": request.user,
                        },
                    )
            # Defaults drop every fixed time; a save replaces only the events it listed.
            changed = events.keys() if plan["once"] is None else plan["once"].keys()
            for pk in changed:
                times = (plan["once"] or {}).get(pk, [])
                _set_event_times(tournament, pk, times, events.get(pk), request.user)
        messages.success(request, message)
        return back


def reminder_defaults() -> dict:
    """The suggested reminders (the seed of ``core.notifications.reminders``), with no fixed times."""
    return {
        "offsets": {kind: list(before) for kind, (before, _floor) in reminders.SEED.items()},
        "minimum": {
            kind: list(floor) for kind, (_before, floor) in reminders.SEED.items() if floor
        },
        "once": None,  # every fixed time goes
    }


def _listed_events(tournament):
    """The one-off events the editor lists (at most 40): no series, venue or briefing."""
    from core.team_events.models import VENUE_KINDS, TeamEvent

    return (
        TeamEvent.objects.filter(tournament=tournament, series="")
        .exclude(kind__in=[*VENUE_KINDS, TeamEvent.Kind.BRIEFING])
        .order_by("starts_at")[:40]
    )


def _parse_times(post, name: str, tz) -> list:
    """The ``datetime-local`` inputs ``name`` (tournament time) as aware datetimes."""
    import datetime

    found = set()
    for raw in post.getlist(name):
        raw = raw.strip()
        if not raw:
            continue
        try:
            value = datetime.datetime.fromisoformat(raw)
        except ValueError as exc:
            raise reminders.ReminderError(f"{raw!r} is not a date and time.") from exc
        found.add(value.replace(tzinfo=tz) if value.tzinfo is None else value)
    return sorted(found)


def plan_from_post(post, tournament) -> dict:
    """What a posted editor describes. ``offsets_<category>``, ``minimum_<category>`` (rows
    of ``__value``/``__unit``) and ``once_<event pk>`` (datetime-local inputs, tournament
    time) of the events the editor listed."""
    from core.models import tournament_tz

    offsets, floor = {}, {}
    for kind, _title, _hint in EDITOR_BLOCKS:
        offsets[kind] = reminders.parse_rows(post, f"offsets_{kind}")
        low = reminders.parse_rows(post, f"minimum_{kind}")
        if low:
            floor[kind] = low
    tz = tournament_tz(tournament)
    once = {
        str(event.pk): _parse_times(post, f"once_{event.pk}", tz)
        for event in _listed_events(tournament)
    }
    return {"offsets": offsets, "minimum": floor, "once": once}


def _plan_text(offsets: dict, floor: dict, fixed: int) -> str:
    """Reminders in words: the times per category, the least a team may be sent, one-offs."""
    parts = []
    for kind, title, _hint in EDITOR_BLOCKS:
        times = ", ".join(reminders.describe(m) for m in offsets.get(kind) or []) or "none"
        parts.append(f"{title}: {times} before")
    least = "; ".join(
        f"{title} {', '.join(reminders.describe(m) for m in floor[kind])}"
        for kind, title, _hint in EDITOR_BLOCKS
        if floor.get(kind)
    )
    parts.append(f"least a team may be sent: {least or 'no minimum'}")
    parts.append(
        f"{fixed} fixed time{'s' if fixed != 1 else ''} for one-off calendar items"
        if fixed
        else "no fixed times for one-off calendar items"
    )
    return "; ".join(parts)


def reminder_reset_text(saved, events) -> dict:
    """What "Back to the suggested reminders" drops and what it puts in their place."""
    defaults = reminder_defaults()
    offsets = {kind: _befores(rule.reminders) for kind, rule in saved.items()}
    floor = {kind: _befores(rule.minimum) for kind, rule in saved.items()}
    fixed = sum(len(_fixed(rule.reminders)) for rule in events.values())
    return {
        "replaces": (
            "nothing is saved yet, so only what you have typed on this page and not saved"
            if not saved
            else f"the saved reminders ({_plan_text(offsets, floor, fixed)}), "
            "and anything typed on this page and not saved"
        ),
        "by": (
            f"the suggested reminders ({_plan_text(defaults['offsets'], defaults['minimum'], 0)})"
        ),
    }


def _reset_token(tournament, saved, events):
    return reminders.edit_token(tournament, [*saved.values(), *events.values()])


def reminder_context(tournament, conf=None) -> dict:
    """What the Reminders panel shows (P-S13b'): the event categories (Match first), the
    ``mode="where"`` tree of the levels, and whether anything is saved yet. Before anything is
    saved the panel shows the suggested reminders."""
    from core.forms.audience import AudienceField
    from core.notifications import reminders_describe

    saved = _tournament_rules(tournament)
    events = _event_rules(tournament)
    field = AudienceField(mode="where", required=False)
    field.bind(tournament)
    labels = reminders_describe.category_labels(tournament)
    ordered = [reminders.MATCH, *(k for k in labels if k != reminders.MATCH)]
    return {
        "reminder_categories": [(k, labels[k]) for k in ordered if k in labels],
        "reminder_tree": field.widget.render("level", [], {"id": "rem-level"}),
        "reminders_unset": not saved,
        "reminder_reset": reminder_reset_text(saved, events),
        "reminder_reset_token": _reset_token(tournament, saved, events),
        "reminder_units": [unit for unit, _ in reminders.UNITS],
    }
