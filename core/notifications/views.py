"""Notification pages. Settings here; the log and lookup land in a later PR."""

from django.utils import timezone
from django.views.generic import UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin
from core.models import NotificationSettings, NotifierStatus
from core.notifications.forms import NotificationSettingsForm
from core.roles import Cap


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
        if conf.enabled and "enabled" in form.changed_data:
            conf.enabled_at = timezone.now()
            conf.enabled_by = self.request.user
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = NotifierStatus.objects.filter(pk=1).first()
        ctx["notifier"] = status
        ctx["notifier_stale"] = status is None or status.is_stale()
        ctx["notifier_age"] = status.age_seconds() if status else None
        return ctx
