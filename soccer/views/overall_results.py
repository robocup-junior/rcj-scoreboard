"""Publishing the overall results by hand (D-V4-14): the final ranking and the awards."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import View

from core.archive import locks_tournament
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    SoccerStageMixin,
    StageScopedMixin,
)
from core.models import League
from core.roles import Cap
from soccer import overall_results, place_overrides


class _PublishView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    http_method_names = ["post", "options"]

    def _wants_published(self) -> bool:
        return self.request.POST.get("action") != "unpublish"

    def _back(self):
        nxt = self.request.POST.get("next", "")
        return redirect(
            nxt if nxt.startswith("/") and not nxt.startswith("//") else self._default_back()
        )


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
        if overall_results.set_final_ranking_published(league, publish):
            messages.success(
                request,
                f"The final ranking of {league.name} is now public (with the places you set by "
                "hand, if any)."
                if publish
                else f"The final ranking of {league.name} is internal again: the public sees the "
                "live standings only.",
            )
        else:
            messages.info(request, "Nothing changed: it was already like that.")
        return self._back()


class AwardsPublishView(_PublishView):
    required_caps = Cap.DOCS_CONFIGURE

    def _default_back(self):
        return self.url("soccer:award_ranking")

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        publish = self._wants_published()
        if overall_results.set_awards_published(self.tournament, publish):
            messages.success(
                request,
                "The award ranking is now public (every league of this tournament)."
                if publish
                else "The award ranking is internal again.",
            )
        else:
            messages.info(request, "Nothing changed: it was already like that.")
        return self._back()


class PlaceOverrideView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """Set or reset a team's shown place in a stage's table, with a required reason."""

    required_caps = Cap.SCHEDULE_EDIT
    http_method_names = ["post", "options"]

    def _back(self):
        return redirect(self.url("soccer:stage_standings", pk=self.stage.pk))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, "Choose a team of this league. Nothing was changed.")
            return self._back()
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


class QualifyOverrideView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """Mark a team qualified or not against the computed cut, with a required reason, or reset."""

    required_caps = Cap.SCHEDULE_EDIT
    http_method_names = ["post", "options"]

    def _back(self):
        return redirect(self.url("soccer:stage_standings", pk=self.stage.pk))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, "Choose a team of this league. Nothing was changed.")
            return self._back()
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
