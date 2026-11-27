"""The "Breaks and ceremonies" step of the setup wizard: add the ticked lines as events."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.setup import breaks as breaks_setup
from core.team_events.overlaps import summarise
from core.team_events.service import TeamEventNeedsConfirmation
from core.web.nav import safe_next_url


class SetupBreaksAddView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """POST ``line`` (the ticked line keys) and ``start__<key>`` (HH:MM): make those events.
    Adding never deletes and never duplicates: a day that has the event is left alone."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        chosen = {
            key: request.POST.get(f"start__{key}", "").strip()
            for key in request.POST.getlist("line")
        }
        minutes = {key: request.POST.get(f"minutes__{key}", "").strip() for key in chosen}
        if not chosen:
            messages.info(request, "Nothing was ticked, so nothing was added.")
        else:
            confirm = request.POST.get("confirm_overlaps") == "1"
            try:
                with transaction.atomic():
                    created, errors = breaks_setup.create(
                        self.tournament, chosen, minutes, confirm=confirm
                    )
            except TeamEventNeedsConfirmation as exc:
                return render(
                    request,
                    "calendar/breaks_confirm.html",
                    {
                        "tournament": self.tournament,
                        "warnings": summarise(exc.warnings),
                        "post": request.POST,
                        "chosen": list(chosen),
                        "cancel_url": safe_next_url(request)
                        or reverse("tournament:calendar", kwargs={"slug": self.tournament.slug}),
                    },
                )
            for error in errors:
                messages.error(request, error)
            if created:
                messages.success(request, f"Added {len(created)} calendar item(s) to the calendar.")
            elif not errors:
                messages.info(request, "Those are on the calendar already.")
        return redirect(
            safe_next_url(request)
            or reverse("tournament:calendar", kwargs={"slug": self.tournament.slug})
        )
