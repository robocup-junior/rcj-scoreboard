"""Publishing the final ranking by hand, and setting a team's place or qualification by hand."""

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
from soccer.results.place_overrides import PLACE, QUALIFICATION, Override


class FinalRankingPublishView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    required_caps = Cap.SCHEDULE_EDIT
    http_method_names = ["post", "options"]

    def _back(self):
        return redirect(safe_next_url(self.request) or self.url("soccer:league_standings"))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        publish = request.POST.get("action") != "unpublish"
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


class OverrideView(View):
    """Set a value an organizer puts over a team's computed one, with a required reason, or reset
    it. A subclass is scoped to a league, and says how the value is read, stored and named."""

    http_method_names = ["post", "options"]
    #: The posted field, and what the page of a refused save calls it.
    field = label = ""
    unknown_team = "Choose a team of this league. Nothing was changed."
    bad_value = ""
    #: What a reset goes back to: "the computed ...".
    computed = "value"

    def latest_url(self) -> str:
        raise NotImplementedError

    def token(self, team) -> str:
        raise NotImplementedError

    def parse(self, raw: str):
        """The posted value, None when it is not one."""
        raise NotImplementedError

    def save(self, team, value, reason: str) -> str:
        """Store it; returns what the message says about the team."""
        raise NotImplementedError

    def reset(self, team) -> bool:
        raise NotImplementedError

    def draft(self, team) -> dict:
        """What the person posted, for the page of a refused save."""
        post = self.request.POST
        reset = post.get("action") == "reset"
        return {
            "Team": team.name,
            self.label: "Reset to computed" if reset else self.words(post.get(self.field, "")),
            "Reason": post.get("reason", ""),
        }

    def words(self, raw: str) -> str:
        return raw

    def _back(self):
        return redirect(safe_next_url(self.request) or self.latest_url())

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, self.unknown_team)
            return self._back()
        if not posted_token_matches(self.token(team), request.POST):
            return render(
                request,
                "crud/conflict.html",
                {
                    "error": FORM_STALE,
                    "settings": self.draft(team),
                    "latest_url": self.latest_url(),
                },
                status=409,
            )
        if request.POST.get("action") == "reset":
            if self.reset(team):
                messages.success(request, f"{team.name} is back to the computed {self.computed}.")
            else:
                messages.info(request, f"{team.name} was not overridden.")
            return self._back()
        value = self.parse(request.POST.get(self.field, "").strip())
        reason = request.POST.get("reason", "").strip()
        if value is None:
            messages.error(request, self.bad_value)
        elif not reason:
            messages.error(request, "Say why in a short reason. Nothing was changed.")
        else:
            messages.success(request, f"{team.name} {self.save(team, value, reason)}")
        return self._back()


class _StageOverrideView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, OverrideView):
    required_caps = Cap.SCHEDULE_EDIT
    override: Override

    def latest_url(self):
        return self.url("soccer:stage_standings", pk=self.stage.pk)

    def token(self, team):
        return self.override.token(team, self.override.of(self.stage.pk).get(team.pk))

    def save(self, team, value, reason):
        self.override.set(self.stage, team, value, reason, self.request.user)
        return self.saved(value)

    def reset(self, team):
        return self.override.reset(self.stage, team)


class PlaceOverrideView(_StageOverrideView):
    """A team's shown place in a stage's table."""

    override = PLACE
    field, label = "place", "Place"
    bad_value = "The place must be a whole number from 1 up. Nothing was changed."
    computed = "place"

    def parse(self, raw):
        try:
            place = int(raw)
        except ValueError:
            return None
        return place if 1 <= place <= 999 else None

    def saved(self, place):
        return f"is shown in place {place} (overridden)."


class QualifyOverrideView(_StageOverrideView):
    """A team qualified or not, against the computed cut."""

    override = QUALIFICATION
    field, label = "qualifies", "Qualification"
    bad_value = "Choose qualified or not qualified. Nothing was changed."
    computed = "cut"

    def words(self, raw):
        return {"yes": "Qualified", "no": "Not qualified"}.get(raw, "")

    def parse(self, raw):
        return {"yes": True, "no": False}.get(raw)

    def saved(self, qualifies):
        mark = "qualified" if qualifies else "not qualified"
        return f"is marked {mark} (overridden). Advance will pre-tick accordingly."
