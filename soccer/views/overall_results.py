"""Publishing the overall results by hand (D-V4-14): the final ranking and the awards."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import View

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League
from core.roles import Cap
from soccer import overall_results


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
                f"The final ranking of {league.name} is now public."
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
