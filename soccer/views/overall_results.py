"""Publishing the overall results by hand (D-V4-14): the final ranking and the awards."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.generic import View

from core.archive import locks_tournament
from core.concurrency import FORM_STALE, posted_token_matches
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    SoccerStageMixin,
    StageScopedMixin,
)
from core.models import League
from core.roles import Cap
from core.web.nav import safe_next_url
from soccer.results import overall as overall_results
from soccer.results import place_overrides


class _PublishView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    http_method_names = ["post", "options"]

    def _wants_published(self) -> bool:
        return self.request.POST.get("action") != "unpublish"

    def _back(self):
        return redirect(safe_next_url(self.request) or self._default_back())


class FinalRankingPublishView(_PublishView):
    required_caps = Cap.SCHEDULE_EDIT

    def _default_back(self):
        return self.url("soccer:league_standings")

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        publish = self._wants_published()
        league = League.objects.select_for_update().get(pk=self.league.pk)
        if publish and not overall_results.final_ranking_ready(league):
            messages.error(
                request,
                f"The last stage of {league.name} is not finished yet, so there is no final "
                "ranking to publish. Nothing was changed.",
            )
            return self._back()
        if overall_results.set_final_ranking_published(league, publish):
            messages.success(
                request,
                f"The final ranking of {league.name} is now public (with the places you set by "
                "hand, if any)."
                if publish
                else f"The final ranking of {league.name} is unpublished: others see only the "
                "live points tables; knockout rankings stay hidden.",
            )
        else:
            messages.info(request, "Nothing changed: it was already like that.")
        return self._back()


class _StageOverrideView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    required_caps = Cap.SCHEDULE_EDIT
    http_method_names = ["post", "options"]

    def _back(self):
        return redirect(self.url("soccer:stage_standings", pk=self.stage.pk))

    def _stale(self, team, label, value):
        """The 409 page: someone changed this team's override since the form was opened."""
        reset = self.request.POST.get("action") == "reset"
        draft = {
            "Team": team.name,
            label: "Reset to computed" if reset else value,
            "Reason": self.request.POST.get("reason", ""),
        }
        return render(
            self.request,
            "crud/conflict.html",
            {
                "error": FORM_STALE,
                "settings": draft,
                "latest_url": self.url("soccer:stage_standings", pk=self.stage.pk),
            },
            status=409,
        )


class PlaceOverrideView(_StageOverrideView):
    """Set or reset a team's shown place in a stage's table, with a required reason."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, "Choose a team of this league. Nothing was changed.")
            return self._back()
        current = place_overrides.current(self.stage).get(team.pk)
        if not posted_token_matches(place_overrides.place_token(team, current), request.POST):
            return self._stale(team, "Place", request.POST.get("place", ""))
        if request.POST.get("action") == "reset":
            if place_overrides.reset_override(self.stage, team):
                messages.success(request, f"{team.name} is back to the computed place.")
            else:
                messages.info(request, f"{team.name} was not overridden.")
            return self._back()
        reason = request.POST.get("reason", "").strip()
        try:
            place = int(request.POST.get("place", "").strip())
        except ValueError:
            place = 0
        if place < 1 or place > 999:
            messages.error(
                request, "The place must be a whole number from 1 up. Nothing was changed."
            )
        elif not reason:
            messages.error(request, "Say why in a short reason. Nothing was changed.")
        else:
            place_overrides.set_override(self.stage, team, place, reason, request.user)
            messages.success(request, f"{team.name} is shown in place {place} (overridden).")
        return self._back()


class QualifyOverrideView(_StageOverrideView):
    """Mark a team qualified or not against the computed cut, with a required reason, or reset."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, "Choose a team of this league. Nothing was changed.")
            return self._back()
        current = place_overrides.qualify_current(self.stage).get(team.pk)
        if not posted_token_matches(place_overrides.qualify_token(team, current), request.POST):
            choice = {"yes": "Qualified", "no": "Not qualified"}.get(
                request.POST.get("qualifies"), ""
            )
            return self._stale(team, "Qualification", choice)
        if request.POST.get("action") == "reset":
            if place_overrides.reset_qualify(self.stage, team):
                messages.success(request, f"{team.name} is back to the computed cut.")
            else:
                messages.info(request, f"{team.name} was not overridden.")
            return self._back()
        reason = request.POST.get("reason", "").strip()
        choice = request.POST.get("qualifies")
        if choice not in ("yes", "no"):
            messages.error(request, "Choose qualified or not qualified. Nothing was changed.")
        elif not reason:
            messages.error(request, "Say why in a short reason. Nothing was changed.")
        else:
            place_overrides.set_qualify(self.stage, team, choice == "yes", reason, request.user)
            messages.success(
                request,
                f"{team.name} is marked {'qualified' if choice == 'yes' else 'not qualified'} "
                "(overridden). Advance will pre-tick accordingly.",
            )
        return self._back()
