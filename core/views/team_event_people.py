"""People running events: a host records an account's consent to schedule emails (#435, #184).

Volunteer and staff accounts are a #184 audience. They can switch their own emails on from
the tournament page; here a host records that one agreed (who, when, how are on the audited
opt-in) and the person gets the one welcome mail with the unsubscribe link.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.notifications.models import NotificationOptIn
from core.roles import Cap


class TeamEventPeopleView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    template_name = "team_events/people.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def rows(self):
        from core.team_events.notify import notifiable_users

        on = {
            email.lower()
            for email in NotificationOptIn.objects.filter(
                tournament=self.tournament, opted_out_at__isnull=True
            ).values_list("email", flat=True)
        }
        return [
            {"user": user, "on": user.email.strip().lower() in on}
            for user in notifiable_users(self.tournament).order_by("email")
        ]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(rows=self.rows(), errors=kwargs.get("errors", []))
        return ctx

    def locked_post(self, request, *args, **kwargs):
        from core.notifications import optin

        errors, done = [], 0
        for row in self.rows():
            user, key = row["user"], row["user"].pk
            wants = request.POST.get(f"notify_{key}") == "on"
            if wants and not row["on"] and request.POST.get(f"consent_{key}") != "on":
                errors.append(f"{user.email}: tick that they agreed before switching it on.")
                continue
            if wants != row["on"]:
                optin.apply_host_choice(
                    self.tournament,
                    user.email,
                    notify=wants,
                    recorded_by=request.user,
                    note="Agreed to receive schedule emails (ticked on the people running calendar items page)",
                )
                done += 1
        if errors:
            return self.render_to_response(self.get_context_data(errors=errors), status=400)
        messages.success(request, f"Saved ({done} changed).")
        return redirect(self.url("tournament:team_event_people"))
