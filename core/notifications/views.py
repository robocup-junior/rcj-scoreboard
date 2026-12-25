"""Notification pages: settings, a person's own switch, and the token-gated manage page."""

from contextlib import suppress
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView, UpdateView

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
    SiteSettings,
    Team,
    TeamFollow,
)
from core.notifications import follow, reminders
from core.notifications import optin as optins
from core.notifications.audience import enable_counts, follows_on, has_extra_role
from core.notifications.forms import NotificationSettingsForm
from core.notifications.lookup import explain
from core.notifications.preview import Preview, preview
from core.notifications.reminder_reset import ReminderReset
from core.people.models import Person
from core.ratelimit import client_ip, spent
from core.roles import Cap
from core.team_events.categories import label_map
from core.teams.contacts import linked_teams
from core.text import counted
from core.views.auth import _rate_limit_email_key
from core.web.crud import FormPageMixin
from core.web.nav import safe_next_url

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
        # Switching on "email referees who haven't activated yet" mails people too:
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
        # Mail that would go out at once because of this save.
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
                    f"{counted(added, 'referee')} without an account yet will get "
                    "a welcome message and then the schedule emails.",
                )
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

    def locked_post(self, request, *args, **kwargs):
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
        messages.success(request, f"Queued {counted(count, 'welcome email')}.")
        return redirect(self.url("tournament:notification_welcome"))


class MyNotificationsView(TournamentLockedPostMixin, LoginRequiredVisibleMixin, View):
    """POST only: the caller switches their own schedule emails on or off.

    Only for a contact of a team here or a referee linked to this tournament, and only for
    their own login address; anything else is a 403.
    """

    http_method_names = ["post"]

    required_role = "a team contact, referee or staff member of this tournament"

    def has_required_role(self) -> bool:
        return (
            linked_teams(self.request.user).filter(league__tournament=self.tournament).exists()
            or self.tournament.referees.filter(
                person__user=self.request.user, person__status=Person.Status.APPROVED, active=True
            ).exists()
            or has_extra_role(self.request.user, self.tournament)
        )

    def locked_post(self, request, *args, **kwargs):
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
        return redirect(safe_next_url(request) or self.url("tournament:dashboard"))


@method_decorator(never_cache, name="dispatch")
class _TokenPage(View):
    """A page opened by a link in an e-mail: the token in it is the only credential, and the
    page shows nothing about anyone else. ``row_name`` is what the template calls the row the
    token belongs to; an unknown token has none and changes nothing."""

    row_name = "follow"

    def find(self, token):
        return TeamFollow.objects.select_related("team", "tournament").filter(token=token).first()

    def answer(self, row, *, status=200, **context):
        return render(
            self.request, self.template_name, {self.row_name: row, **context}, status=status
        )

    def get(self, request, token):
        return self.answer(self.find(token))

    def post(self, request, token):
        if spent(request, type(self).__name__, "30/h", client_ip):
            return self.answer(None, status=429, limited=True)
        row = self.find(token)
        return self.answer(None) if row is None else self.act(request, row)


def _is_one_click(request) -> bool:
    """The RFC 8058 one-click unsubscribe, which a mail client posts without a session. A page
    that takes it is ``csrf_exempt``."""
    return request.POST.get("List-Unsubscribe") == "One-Click"


def _unsubscribed():
    return HttpResponse("Unsubscribed.", content_type="text/plain")


@method_decorator(csrf_exempt, name="dispatch")
class NotifyManageView(_TokenPage):
    """``/notify/<token>/``: what one address receives. Opting out works on archived tournaments;
    switching things back on there is refused."""

    template_name = "notifications/manage.html"
    row_name = "optin"

    def find(self, token):
        return (
            NotificationOptIn.objects.select_related("tournament")
            .filter(manage_token=token)
            .first()
        )

    def answer(self, row, **context):
        return super().answer(row, tournament=row and row.tournament, **context)

    def act(self, request, optin):
        post, one_click = request.POST, _is_one_click(request)
        saved = True
        with audit_context(additional_data={"via": "manage_link"}):
            if one_click or post.get("action") == "optout":
                optins.opt_out(optin)
            else:
                saved = optins.save_own_choice(
                    optin,
                    reminders=bool(post.get("reminders")),
                    changes=bool(post.get("changes")),
                )
        if one_click:
            return _unsubscribed()
        if not saved:
            return self.answer(optin, status=423, archived_refused=True)
        return self.answer(optin, saved=True)


class NotificationLookupView(_MailScopeMixin, TemplateView):
    """ "Why wasn't I notified?" for one address. A committee sees what is about the teams it may
    mail, and referees with ``referees.manage``; visitors who follow a team are for hosts
    only."""

    template_name = "notifications/lookup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        email = (self.request.GET.get("email") or "").strip().lower()
        status = NotifierStatus.current()
        ctx["email"] = email
        ctx["notifier_stale"] = status is None or status.is_stale()
        ctx["sending_on"] = SiteSettings.sends_mail()
        if email:
            ctx.update(
                explain(
                    self.tournament,
                    email,
                    teams=self.mail_teams(),
                    referees=self.sees_referees(),
                    everything=self.staff.everything,
                ),
                deliveries=self.mail_emails().filter(
                    kind__in=OutboundEmail.NOTIFICATION_KINDS, to_email__iexact=email
                )[:20],
            )
        return ctx


# --- public follow ----------------------------------------------------------------------------

FOLLOW_NEUTRAL = (
    "If this address can receive e-mail, we have sent it a confirmation link. "
    "Following starts once you open it."
)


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
        by_ip = spent(request, "follow-ip", "10/h", client_ip)
        by_address = spent(request, "follow-address", "3/d", _rate_limit_email_key)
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
        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            row = follow.follow_of(team, email)
            if request.POST.get("action") == "stop":
                follow.stop(row, "unsubscribed by signed-in account")
                messages.info(request, f"You no longer get notifications for {team.name}.")
                return
            if row is not None and row.active:
                return
            row = row or TeamFollow(tournament=self.tournament, team=team, email=email)
            row.unsubscribed_at = None
            follow.confirm(row, "confirmed by signed-in account")
        messages.success(request, f"You get notifications for {team.name}.")

    def _queue_confirmation(self, team, email):
        with transaction.atomic(), suppress(TournamentArchived):
            lock_tournament(self.tournament.pk)
            follow.request(team, email)


class NotifyConfirmView(_TokenPage):
    """``/notify/confirm/<token>/``: GET shows a button, POST confirms, so mail scanners that
    prefetch links cannot confirm for the person."""

    template_name = "notifications/confirm.html"

    def act(self, request, row):
        if row.tournament.is_archived or not follows_on(row.tournament):
            return self.answer(row, status=423, refused=True)
        if row.confirmed_at is None:  # an old link after unsubscribing must not re-subscribe
            follow.confirm(row)
        return self.answer(row, done=True)


@method_decorator(csrf_exempt, name="dispatch")
class NotifyFollowManageView(_TokenPage):
    """``/notify/follow/<token>/``: stop following. Allowed on archived tournaments
    (withdrawing consent always is)."""

    template_name = "notifications/follow_manage.html"

    def act(self, request, row):
        follow.stop(row)
        return _unsubscribed() if _is_one_click(request) else self.answer(row, done=True)


# --- the tournament's reminders ----------------------------------------------------------------


class NotificationRemindersView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """POST: back to the suggested reminders (``ReminderReset``)."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        back = redirect(safe_next_url(request) or self.url("tournament:notification_settings"))
        reset = ReminderReset(self.tournament)
        if not posted_token_matches(reset.token, request.POST):
            return render(
                request,
                "crud/conflict.html",
                {"error": FORM_STALE, "latest_url": back.url},
                status=409,
            )
        reset.restore(request.user)
        messages.success(request, "The default reminders are back.")
        return back


def reminder_context(tournament) -> dict:
    """What the Reminders panel of the settings page shows: the event categories (Match first),
    the tree of the places a rule can be set at, and what the reset would do."""
    from core.forms.audience import AudienceField

    reset = ReminderReset(tournament)
    field = AudienceField(mode="where", required=False)
    field.bind(tournament)
    labels = label_map(tournament)
    ordered = [reminders.MATCH, *(k for k in labels if k != reminders.MATCH)]
    return {
        "reminder_categories": [(k, labels[k]) for k in ordered if k in labels],
        "reminder_tree": field.widget.render("level", [], {"id": "rem-level"}),
        "reminders_unset": not reset.saved,
        "reminder_reset": reset,
        "reminder_units": [unit for unit, _ in reminders.UNITS],
    }
