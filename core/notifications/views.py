"""Notification pages: settings, a person's own switch, and the token-gated manage page."""

from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.utils.decorators import method_decorator
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_lazy, ngettext, pgettext, pgettext_lazy
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView, UpdateView
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.concurrency import ModelForm
from core.ids import parse_pk
from core.mail.language import language_of_address
from core.mail.views import _MailScopeMixin
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    LoginRequiredVisibleMixin,
    PublicOrMemberMixin,
    TournamentLockedPostMixin,
)
from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifierStatus,
    OutboundEmail,
    SiteSettings,
    Team,
    TeamFollow,
    tournament_tz,
)
from core.notifications import optin as optins
from core.notifications.audience import audience, enable_counts, follows_on, has_extra_role
from core.notifications.preview import Preview, preview
from core.notifications.reminder_views import (
    NotificationRemindersView,  # noqa: F401
    plan_from_post,  # noqa: F401
    reminder_context,
)
from core.notifications.wording import confirm_follow
from core.people.models import Person
from core.ratelimit import client_ip
from core.roles import Cap
from core.teams.contacts import linked_teams
from core.web.crud import FormPageMixin
from core.web.nav import safe_next_url

CONFIRM_FIELD = "confirm_enable"
DUE_FIELD = "confirm_due"


class NotificationSettingsForm(ModelForm):
    class Meta:
        model = NotificationSettings
        fields = [
            "enabled",
            "reminders_enabled",
            "changes_enabled",
            "batch_minutes",
            "email_unactivated_referees",
            "public_follow_enabled",
            "reply_to",
        ]
        labels = {
            "enabled": pgettext_lazy("notifications", "Enabled"),
            "reminders_enabled": gettext_lazy("Reminders"),
            "changes_enabled": gettext_lazy("Schedule change e-mails"),
            "reply_to": gettext_lazy("Reply to"),
        }

    def clean_batch_minutes(self):
        value = self.cleaned_data["batch_minutes"]
        if not 0 <= value <= 60:
            raise forms.ValidationError(gettext("Choose between 0 and 60 minutes."))
        return value


class NotificationSettingsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, FormPageMixin, UpdateView
):
    """The row is created by the first POST; a GET shows defaults and writes nothing."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = NotificationSettingsForm
    template_name = "notifications/settings.html"
    submit_label = pgettext_lazy("button", "Save")

    def get_object(self, queryset=None):
        return NotificationSettings.for_tournament(self.tournament)

    def get_form_title(self):
        return gettext("Notifications")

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
                text = ngettext(
                    "%(count)s referee without an account yet will get "
                    "a welcome message and then the schedule emails.",
                    "%(count)s referees without an account yet will get "
                    "a welcome message and then the schedule emails.",
                    added,
                )
                messages.info(self.request, text % {"count": added})
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = NotifierStatus.current()
        ctx["notifier"] = status
        ctx["notifier_stale"] = status is None or status.is_stale()
        ctx["notifier_age"] = status.age_seconds() if status else None
        ctx["sending_on"] = SiteSettings.sends_mail()
        ctx.update(reminder_context(self.tournament))
        return ctx


def _safe_next(request, fallback: str) -> str:
    return safe_next_url(request, post_only=True) or fallback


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
            messages.error(
                request, gettext("Switch notifications on first: nobody is messaged while off.")
            )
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
        text = ngettext(
            "Queued %(count)s welcome email.", "Queued %(count)s welcome emails.", count
        )
        messages.success(request, text % {"count": count})
        return redirect(self.url("tournament:notification_welcome"))


def _is_one_click(request) -> bool:
    """A mail program's RFC 8058 one-click opt-out, not a person on the page."""
    return request.POST.get("List-Unsubscribe") == "One-Click"  # not translated


class MyNotificationsView(TournamentLockedPostMixin, LoginRequiredVisibleMixin, View):
    """POST only: the caller switches their own schedule emails on or off.

    Only for a contact of a team here or a referee linked to this tournament, and only for
    their own login address; anything else is a 403.
    """

    http_method_names = ["post"]

    # Part of the English sentence of the 403 page.
    required_role = "a team contact, referee or staff member of this tournament"  # not translated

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
            raise PermissionDenied(gettext("You can only change your own notifications."))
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


@method_decorator(never_cache, name="dispatch")
class _TokenNotifyView(View):
    """Shared token-gated notification GET/POST skeleton with 30/h POST rate limiting."""

    template_name = ""

    def get_record(self, token):
        raise NotImplementedError

    def render_get(self, request, record):
        raise NotImplementedError

    def handle_post(self, request, record):
        raise NotImplementedError

    def get(self, request, token):
        return self.render_get(request, self.get_record(token))

    @method_decorator(ratelimit(key=client_ip, rate="30/h", method="POST", block=False))
    def post(self, request, token):
        if getattr(request, "limited", False):
            return render(request, self.template_name, {"limited": True}, status=429)
        return self.handle_post(request, self.get_record(token))


@method_decorator(csrf_exempt, name="dispatch")
class NotifyManageView(_TokenNotifyView):
    """``/notify/<token>/``: what one address receives; the token is the only credential.

    The page shows nothing about anyone else. A POST body ``List-Unsubscribe=One-Click``
    is the RFC 8058 one-click opt-out (hence csrf_exempt: the token is the authority).
    Opting out works on archived tournaments; switching things back on there is refused.
    """

    template_name = "notifications/manage.html"

    def get_record(self, token):
        return (
            NotificationOptIn.objects.select_related("tournament")
            .filter(manage_token=token)
            .first()
        )

    def render_get(self, request, optin):
        if optin is None:
            return render(request, self.template_name, {"unknown": True})
        return render(request, self.template_name, {"optin": optin, "tournament": optin.tournament})

    def handle_post(self, request, optin):
        if optin is None:
            return render(request, self.template_name, {"unknown": True})
        body = request.POST
        archived = optin.tournament.is_archived
        with audit_context(additional_data={"via": "manage_link"}):
            if _is_one_click(request) or body.get("action") == "optout":
                optins.opt_out(optin)
            else:
                reminders_on, changes = bool(body.get("reminders")), bool(body.get("changes"))
                switching_on = (
                    not optin.active
                    or (reminders_on and not optin.reminders)
                    or (changes and not optin.changes)
                )
                if archived and switching_on:
                    return render(
                        request,
                        self.template_name,
                        {"optin": optin, "tournament": optin.tournament, "archived_refused": True},
                        status=423,
                    )
                if not reminders_on and not changes:
                    optins.opt_out(optin)
                else:
                    optin.reminders, optin.changes = reminders_on, changes
                    if not optin.active:  # they chose to switch it back on themselves
                        optins.forget_pending(optin)
                        optin.opted_out_at = None
                        optin.opted_in_at = timezone.now()
                        optin.source = NotificationOptIn.Source.SELF
                        optin.recorded_by = None
                    optin.save()
        if _is_one_click(request):
            return HttpResponse("Unsubscribed.", content_type="text/plain")  # not translated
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
    from core.notifications.wording import fmt_when

    if not fp:
        return fp
    return {**fp, "start": fmt_when(fp["start"], tz) if fp.get("start") else ""}


class NotificationLookupView(_NotificationScopeMixin, TemplateView):
    """ "Why wasn't I notified?" for one address, answered by the planner's own dry run."""

    template_name = "notifications/lookup.html"

    def _row_in_scope(self, state, visible_teams: set[int]) -> bool:
        """A tracked item shows to a committee only through its own sport: a team item of a
        league it may mail (to the whole team, or only its members or mentors), a referee item
        with ``referees.manage``."""
        scope = (state.current_fp or state.notified_fp or {}).get("_scope") or ()
        if len(scope) != 2:
            return False
        kind, pk = scope
        if kind in ("team", "team_member", "team_mentor"):
            return pk in visible_teams
        return kind == "referee" and self.sees_referees()

    def get_context_data(self, **kwargs):
        from core.notifications.planner import plan_tournament

        ctx = super().get_context_data(**kwargs)
        email = (self.request.GET.get("email") or "").strip().lower()
        ctx["email"] = email
        ctx["notifier"] = NotifierStatus.current()
        ctx["notifier_stale"] = ctx["notifier"] is None or ctx["notifier"].is_stale()
        ctx["sending_on"] = SiteSettings.sends_mail()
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
        can_view_consent = self.staff.everything or bool(teams) or bool(referees)
        optin = None
        if can_view_consent:
            optin = NotificationOptIn.objects.filter(
                tournament=self.tournament, email__iexact=email, channel="email"
            ).first()
        reasons = []
        if conf is None or not conf.enabled:
            reasons.append(gettext("Notifications are switched off for this tournament."))
        if not teams and not referees and not follows:
            reasons.append(
                gettext(
                    "This address is not a team contact or an active referee sign-in in this "
                    "tournament (a removed contact or inactive referee stops getting messages)."
                )
            )
        if (
            follows
            and conf is not None
            and conf.enabled
            and not conf.public_follow_enabled
            and recipient is None
        ):
            reasons.append(gettext("Public team following is switched off for this tournament."))
        if can_view_consent and optin is None and not follows:
            reasons.append(gettext("They have not opted in: nobody recorded their consent."))
        elif optin is not None and not optin.active and not follows:
            opted_out = timezone.localtime(optin.opted_out_at, tournament_tz(self.tournament))
            day = date_format(opted_out, pgettext("date format", "j M Y H:i T"))
            reasons.append(gettext("They opted out on %(day)s.") % {"day": day})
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

FOLLOW_NEUTRAL = gettext_lazy(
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
            messages.error(request, gettext("Enter a valid email address."))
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
            messages.error(request, gettext("Your account has no email address."))
            return
        stop = request.POST.get("action") == "stop"
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            follow = TeamFollow.objects.filter(team=team, email__iexact=email).first()
            if stop:
                if follow is not None and follow.unsubscribed_at is None:
                    follow.unsubscribed_at = timezone.now()
                    follow.record("unsubscribed by signed-in account")
                    follow.save()
                text = gettext("You no longer get notifications for %(team)s.")
                messages.info(request, text % {"team": team.name})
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
        text = gettext("You get notifications for %(team)s.")
        messages.success(request, text % {"team": team.name})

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
            language = language_of_address(self.tournament, email)
            with translation.override(language):
                texts = confirm_follow(team, self.tournament)
            delivery = OutboundEmail.objects.create(
                tournament=self.tournament,
                to_email=email,
                kind=OutboundEmail.Kind.FOLLOW_CONFIRM,
                team=team,
                sport=team.league.league_type,
                team_name=team.name,
                send_after=timezone.now(),
                subject=texts.pop("subject"),
                payload={
                    **texts,
                    "language": language,
                    "link_path": f"/notify/confirm/{follow.token}/",
                },
                dedupe_key=f"fc:{follow.pk}:{secrets.token_hex(4)}",
            )
            delivery.teams.add(team)


class _FollowTokenView(_TokenNotifyView):
    def get_record(self, token):
        return TeamFollow.objects.select_related("team", "tournament").filter(token=token).first()

    def render_get(self, request, follow):
        return render(request, self.template_name, {"follow": follow})


class NotifyConfirmView(_FollowTokenView):
    """``/notify/confirm/<token>/``: GET shows a button, POST confirms, so mail scanners that
    prefetch links cannot confirm for the person."""

    template_name = "notifications/confirm.html"

    def handle_post(self, request, follow):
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
class NotifyFollowManageView(_FollowTokenView):
    """``/notify/follow/<token>/``: stop following. Works without login; a POST body
    ``List-Unsubscribe=One-Click`` is the RFC 8058 one-click. Allowed on archived
    tournaments (withdrawing consent always is)."""

    template_name = "notifications/follow_manage.html"

    def handle_post(self, request, follow):
        if follow is not None and follow.unsubscribed_at is None:
            follow.unsubscribed_at = timezone.now()
            follow.record("unsubscribed")
            follow.save()
        if _is_one_click(request):
            return HttpResponse("Unsubscribed.", content_type="text/plain")  # not translated
        return render(request, self.template_name, {"follow": follow, "done": True})
