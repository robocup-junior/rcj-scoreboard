"""The setup wizard's own views. State and rules live in ``core.setup.wizard``.

Each step is a normal app page that shows the wizard bar (``templates/setup/_bar.html``). What is
here: the POST that moves the cursor (``SetupMoveView``), what a step adds to its page ("Breaks and
ceremonies", the comms modules; the reminders panel is ``core.views.setup_reminders``), and the
redirects of the old ``setup/...`` addresses.
"""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.generic import RedirectView, View

from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from core.setup import breaks as breaks_setup
from core.setup import wizard
from core.team_events.overlaps import summarise
from core.team_events.service import TeamEventNeedsConfirmation
from core.web.nav import safe_next_url
from soccer.views.inspection import ModuleRegistryView


class _SetupMixin(CapabilityRequiredMixin):
    """Hosts only: the wizard changes tournament-wide settings."""

    required_caps = Cap.TOURNAMENT_SETTINGS


class SetupOverviewView(_SetupMixin, RedirectView):
    """``setup/``: the overview is gone; the steps are the to-dos on the dashboard."""

    permanent = False
    http_method_names = ["get", "head", "options"]

    def get_redirect_url(self, *args, **kwargs):
        return self.url("tournament:dashboard") + "#todo"


class SetupMoveView(_SetupMixin, View):
    """``setup/move/``: POST ``action`` = open, go, continue, back, skip, close or finish.

    A move from a page the cursor has left (``step`` and ``league`` say where the page was) does
    not move again: the page was already saved on its way, so it only goes to where the cursor
    is. That makes "Save and continue" safe when the saved page went on by itself.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            target = self._apply(request, tournament, action)
        if target == "finished":
            # Finish setup: the open steps are the to-dos on the dashboard.
            return redirect(self.url("tournament:dashboard") + "#todo")
        if target is None:
            # Closed: stay where the host was.
            return redirect(safe_next_url(request) or self.url("tournament:dashboard"))
        return redirect(wizard.page_url(tournament, target))

    def _apply(self, request, tournament, action):
        if action == "open":
            if not wizard.enabled(tournament):
                wizard.enable(tournament)
            return wizard.go(tournament, wizard.position(tournament))
        if not wizard.enabled(tournament):
            return None
        here = wizard.normalized(tournament, wizard.position(tournament))
        if action == "close":
            wizard.close(tournament)
            return None
        if action == "finish":
            wizard.finish(tournament)
            return "finished"
        if action == "go":
            key = request.POST.get("key", "")
            if key not in wizard.BY_KEY:
                raise Http404
            return wizard.go(tournament, wizard.Position(key, request.POST.get("league", "")))
        if action not in ("continue", "back", "skip"):
            raise Http404
        was = wizard.Position(request.POST.get("step", here.step), request.POST.get("league", ""))
        if was != here:
            return here
        return {
            "continue": wizard.advance,
            "back": wizard.retreat,
            "skip": wizard.skip,
        }[action](tournament)


class SetupStepRedirect(_SetupMixin, RedirectView):
    """An address of the old wizard: the step ``step_key`` inside the normal pages."""

    permanent = False
    http_method_names = ["get", "head", "options"]
    step_key = ""

    def get_redirect_url(self, *args, **kwargs):
        pos = wizard.normalized(self.tournament, wizard.Position(self.step_key))
        return wizard.page_url(self.tournament, pos)


class SetupBreaksAddView(TournamentLockedPostMixin, _SetupMixin, View):
    """POST ``line`` (the ticked line keys) and ``start__<key>`` (HH:MM): make those events.
    Adding never deletes and never duplicates: a day that has the event is left alone."""

    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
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
                        "cancel_url": safe_next_url(request) or self.url("tournament:calendar"),
                    },
                )
            for error in errors:
                messages.error(request, error)
            if created:
                messages.success(request, f"Added {len(created)} calendar item(s) to the calendar.")
            elif not errors:
                messages.info(request, "Those are on the calendar already.")
        return redirect(safe_next_url(request) or self.url("tournament:calendar"))


class SetupModulesView(ModuleRegistryView):
    """The registry on the wizard's last step: MAC, team (optional), label / robot number.

    Same form, saves and capabilities as the Inspection pages' registry; a save comes back here.
    """

    template_name = "setup/modules.html"

    def get_success_url(self):
        return self.url("tournament:setup_modules")

    def get_context_data(self, **kwargs):
        has_soccer = League.objects.filter(
            tournament=self.tournament, league_type=League.Type.SOCCER
        ).exists()
        return super().get_context_data(has_soccer=has_soccer, **kwargs)
