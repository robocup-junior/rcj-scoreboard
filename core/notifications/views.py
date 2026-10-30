"""Notification pages: settings, a person's own switch, and the token-gated manage page."""

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import UpdateView
from django_ratelimit.decorators import ratelimit

from core.archive_views import TournamentLockedPostMixin
from core.audit import audit_context
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin, LoginRequiredVisibleMixin
from core.models import NotificationOptIn, NotificationSettings, NotifierStatus
from core.notifications import optin as optins
from core.notifications.audience import enable_counts, has_extra_role
from core.notifications.forms import NotificationSettingsForm
from core.ratelimit import client_ip
from core.roles import Cap
from core.team_contacts import linked_teams

CONFIRM_FIELD = "confirm_enable"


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
        turning_on = conf.enabled and "enabled" in form.changed_data
        if turning_on:
            counts = enable_counts(self.tournament)
            # Switching on mails people: show who it reaches first (every mass mail is
            # confirmed). The count is re-read here, so a stale confirm is shown again.
            if self.request.POST.get(CONFIRM_FIELD) != str(counts["addresses"]):
                return render(
                    self.request,
                    "notifications/settings_confirm.html",
                    {
                        **self.get_context_data(form=form),
                        "counts": counts,
                        "confirm_field": CONFIRM_FIELD,
                        "hidden_fields": [
                            (key, value)
                            for key, values in self.request.POST.lists()
                            if key not in ("csrfmiddlewaretoken", CONFIRM_FIELD)
                            for value in values
                        ],
                    },
                )
            conf.enabled_at = timezone.now()
            conf.enabled_by = self.request.user
        response = super().form_valid(form)
        if turning_on:
            optins.queue_pending_welcomes(self.tournament)
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = NotifierStatus.objects.filter(pk=1).first()
        ctx["notifier"] = status
        ctx["notifier_stale"] = status is None or status.is_stale()
        ctx["notifier_age"] = status.age_seconds() if status else None
        return ctx


def _safe_next(request, fallback: str) -> str:
    target = request.POST.get("next", "")
    ok = url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()})
    return target if target and ok else fallback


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
            or tournament.referees.filter(user=user, active=True).exists()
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
            return render(request, self.template_name, {"unknown": True}, status=404)
        return render(request, self.template_name, {"optin": optin, "tournament": optin.tournament})

    @method_decorator(ratelimit(key=client_ip, rate="30/h", method="POST", block=False))
    def post(self, request, token):
        optin = self._optin(token)
        if getattr(request, "limited", False):
            return render(request, self.template_name, {"limited": True}, status=429)
        if optin is None:
            return render(request, self.template_name, {"unknown": True}, status=404)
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
