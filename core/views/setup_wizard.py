"""The setup wizard's own views (#310): the controls and the overview.

The wizard has no configuration pages of its own: each step is a normal app page that shows the
wizard bar (``templates/setup/_bar.html``). What is here is the POST that moves the cursor
(``SetupMoveView``), the redirect from the old overview, and the redirects that keep the old
``setup/...`` addresses working.
State and rules live in ``core.setup.wizard``.
"""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import RedirectView, View

from core.archive import lock_tournament
from core.calendar.api_replies import BadRequest, json_reply
from core.concurrency import snapshot_token
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.notifications import reminders
from core.notifications import reminders_describe as rd
from core.roles import Cap
from core.setup import breaks as breaks_setup
from core.setup import wizard
from core.team_events.overlaps import summarise
from core.team_events.service import TeamEventNeedsConfirmation
from core.views.calendar_api import _RemindersWriteApi
from core.web.nav import safe_next_url

REMINDERS_STALE = gettext_lazy("These reminders changed since you opened them. Nothing was saved.")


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
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            target = self._apply(request, tournament, action)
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


class StepRedirect(_SetupMixin, RedirectView):
    """An address of the old wizard, now a step of the wizard inside the normal pages."""

    permanent = False
    http_method_names = ["get", "head", "options"]
    step_key = ""

    def get_redirect_url(self, *args, **kwargs):
        pos = wizard.normalized(self.tournament, wizard.Position(self.step_key))
        return wizard.page_url(self.tournament, pos)


class SetupBreaksAddView(TournamentLockedPostMixin, _SetupMixin, View):
    """POST ``line`` (the ticked line keys) and ``start__<key>`` (HH:MM): make those events."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        chosen = {
            key: request.POST.get(f"start__{key}", "").strip()
            for key in request.POST.getlist("line")
        }
        minutes = {key: request.POST.get(f"minutes__{key}", "").strip() for key in chosen}
        fallback = reverse("tournament:calendar", kwargs={"slug": self.tournament.slug})
        if not chosen:
            messages.info(request, _("Nothing was ticked, so nothing was added."))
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
                        "cancel_url": safe_next_url(request) or fallback,
                    },
                )
            for error in errors:
                messages.error(request, error)
            if created:
                added = _("Added %(count)s calendar item(s) to the calendar.")
                messages.success(request, added % {"count": len(created)})
            elif not errors:
                messages.info(request, _("Those are on the calendar already."))
        return redirect(safe_next_url(request) or fallback)


def _shown_reminders(tournament, level, category) -> dict:
    panel = rd.step_panel(tournament, level, category)
    seen = {key: panel[key] for key in ("level", "category", "rows", "at", "now")}
    return {**panel, "token": snapshot_token(tournament, seen)}


class SetupRemindersView(_RemindersWriteApi):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def _read(self, category, value):
        try:
            level = rd.level_of_value(self.tournament, value)
            return level, _shown_reminders(self.tournament, level, category)
        except rd.PanelError as exc:
            raise BadRequest(str(exc)) from exc

    def get(self, request, *args, **kwargs):
        category = request.GET.get("category", "match")
        _level, panel = self._read(category, request.GET.get("level", "everyone"))
        return json_reply(panel)

    def post(self, request, *args, **kwargs):
        body = self.body()
        level, panel = self._read(body.get("category", "match"), body.get("level", "everyone"))
        sel = rd.category_sel(panel["category"])
        verb, minutes, at = self.parse_reminder_write(body)
        bullets = rd.describe_change(self.tournament, level, sel, verb, minutes, at)
        if body.get("preview"):
            return json_reply({"bullets": bullets, **panel})

        def _apply():
            reminders.seed(self.tournament)
            rd.apply(self.tournament, level, sel, verb, minutes, user=request.user, at=at)
            return _shown_reminders(self.tournament, level, panel["category"])

        after, conflict = self.commit_reminders(
            token_fn=lambda: _shown_reminders(self.tournament, level, panel["category"])["token"],
            posted_token=body.get("token"),
            stale_payload={"stale": True, "error": REMINDERS_STALE, "errors": [REMINDERS_STALE]},
            apply_fn=_apply,
        )
        if conflict is not None:
            return conflict
        return json_reply(
            {
                "ok": True,
                "message": _("Saved: %(now)s for %(line)s")
                % {"now": after["now"], "line": after["line"]},
                "bullets": bullets,
                **after,
            }
        )
