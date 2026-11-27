"""The setup wizard's own views (#310): the controls and the overview.

The wizard has no configuration pages of its own: each step is a normal app page that shows the
wizard bar (``templates/setup/_bar.html``). What is here is the POST that moves the cursor
(``SetupMoveView``), the redirect from the old overview, and the redirects that keep the old
``setup/...`` addresses working.
State and rules live in ``core.setup.wizard``.
"""

from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import RedirectView, View

from core.archive import TournamentArchived, lock_tournament
from core.mixins import CapabilityRequiredMixin, archived_response
from core.roles import Cap
from core.setup import wizard
from core.web.nav import safe_next_url


class _SetupMixin(CapabilityRequiredMixin):
    """Hosts only: the wizard changes tournament-wide settings."""

    required_caps = Cap.TOURNAMENT_SETTINGS


class SetupOverviewView(_SetupMixin, RedirectView):
    """``setup/``: the overview is gone; the steps are the to-dos on the dashboard."""

    permanent = False
    http_method_names = ["get", "head", "options"]

    def get_redirect_url(self, *args, **kwargs):
        return reverse("tournament:dashboard", kwargs={"slug": self.tournament.slug}) + "#todo"


class SetupMoveView(_SetupMixin, View):
    """``setup/move/``: POST ``action`` = open, go, continue, back, skip, close or finish.

    A move from a page the cursor has left (``step`` and ``league`` say where the page was) does
    not move again: the page was already saved on its way, so it only goes to where the cursor
    is. That makes "Save and continue" safe when the saved page went on by itself.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                target = self._apply(request, tournament, action)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        if target == "finished":
            # Finish setup: the open steps are the to-dos on the dashboard.
            return redirect(
                reverse("tournament:dashboard", kwargs={"slug": self.tournament.slug}) + "#todo"
            )
        if target is None:
            # Closed: stay where the host was.
            return redirect(
                safe_next_url(request)
                or reverse("tournament:dashboard", kwargs={"slug": self.tournament.slug})
            )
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


class _StepRedirect(_SetupMixin, RedirectView):
    """An address of the old wizard, now a step of the wizard inside the normal pages."""

    permanent = False
    http_method_names = ["get", "head", "options"]
    step_key = ""

    def get_redirect_url(self, *args, **kwargs):
        pos = wizard.normalized(self.tournament, wizard.Position(self.step_key))
        return wizard.page_url(self.tournament, pos)


class SetupLeaguesRedirect(_StepRedirect):
    step_key = "leagues"


class SetupDaysRedirect(_StepRedirect):
    step_key = "breaks"


class SetupVenueRedirect(_StepRedirect):
    step_key = "tables"


class SetupPlansRedirect(_StepRedirect):
    step_key = "stages"


class SetupPeopleRedirect(_StepRedirect):
    step_key = "people"
