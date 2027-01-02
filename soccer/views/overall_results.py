"""Publishing the overall results by hand (D-V4-14): the final ranking and the awards."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import View

from core.archive import locks_tournament
from core.ids import parse_pk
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
        if overall_results.set_final_ranking_published(league, publish):
            private = (
                ""
                if self.tournament.is_public
                else " The tournament is still private, so visitors do not see the ranking until "
                "the tournament is made public."
            )
            messages.success(
                request,
                f"The final ranking of {league.name} is published (with the places you set by "
                f"hand, if any): everyone who can see this tournament sees it.{private}"
                if publish
                else f"The final ranking of {league.name} is unpublished: others see only the "
                "live points tables; knockout rankings stay hidden.",
            )
        else:
            messages.info(request, "Nothing changed: it was already like that.")
        return self._back()


class _StageOverrideView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """Shared base for stage standings place/qualify manual overrides."""

    required_caps = Cap.SCHEDULE_EDIT
    http_method_names = ["post", "options"]
    reset_fn = None
    reset_label = ""

    def _back(self):
        return redirect(self.url("soccer:stage_standings", pk=self.stage.pk))

    def _apply_override(self, request, team, reason: str) -> None:
        raise NotImplementedError

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team_pk = parse_pk(request.POST.get("team"))
        team = self.league.teams.filter(pk=team_pk).first() if team_pk is not None else None
        if team is None:
            messages.error(request, "Choose a team of this league. Nothing was changed.")
            return self._back()
        if request.POST.get("action") == "reset":
            if self.reset_fn(self.stage, team):
                messages.success(
                    request, f"{team.name} is back to the computed {self.reset_label}."
                )
            else:
                messages.info(request, f"{team.name} was not overridden.")
            return self._back()
        self._apply_override(request, team, request.POST.get("reason", "").strip())
        return self._back()


class PlaceOverrideView(_StageOverrideView):
    """Set or reset a team's shown place in a stage's table, with a required reason."""

    reset_fn = staticmethod(place_overrides.reset_override)
    reset_label = "place"

    def _apply_override(self, request, team, reason: str) -> None:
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


class QualifyOverrideView(_StageOverrideView):
    """Mark a team qualified or not against the computed cut, with a required reason, or reset."""

    reset_fn = staticmethod(place_overrides.reset_qualify)
    reset_label = "cut"

    def _apply_override(self, request, team, reason: str) -> None:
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
