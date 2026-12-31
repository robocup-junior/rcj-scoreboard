"""The committee's decision on a result that the referee app sent and the site refused."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.generic import View

from core.concurrency import Stale
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from soccer.models import KeptResult
from soccer.services import kept_results
from soccer.views.match_edit import MatchMixin

#: The buttons of the "Results that were not saved" card.
ACTIONS = {"use": "Use the sent result", "keep": "Keep the match as it is"}


class MatchKeptResultView(MatchMixin, CapabilityRequiredMixin, View):
    """POST ``action`` = ``use`` or ``keep`` for the kept result ``item``."""

    required_caps = Cap.RESULTS_CORRECT

    def capability_league(self):
        return self.get_match().stage.league

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        action, item = request.POST.get("action"), request.POST.get("item", "")
        page = self.edit_url(match) + "#kept-results"
        if action not in ACTIONS or not (item.isdecimal() and len(item) < 19):
            messages.error(request, "Choose what to do with the sent result on the match page.")
            return redirect(page)
        try:
            kept, propagated = kept_results.decide(
                match,
                int(item),
                use=action == "use",
                version=request.POST.get("version"),
                actor=request.user,
            )
        except KeptResult.DoesNotExist:
            messages.error(request, f"{match.code} has no such result.")
            return redirect(page)
        except Stale as exc:
            context = {
                "error": str(exc),
                "latest_url": page,
                "settings": {"Match": match.code, "You chose": ACTIONS[action]},
            }
            return render(request, "crud/conflict.html", context, status=409)
        except kept_results.CannotUse as exc:
            messages.error(request, f"Not saved. {exc}")
            return redirect(page)
        if action == "use":
            messages.success(request, f"Saved {kept.score} as the result of {match.code}.")
        else:
            messages.success(request, f"The result {kept.score} sent for {match.code} is not used.")
        if not propagated:
            messages.warning(
                request,
                f"The bracket after {match.code} was not updated. Please check those matches.",
            )
        return redirect(page)
