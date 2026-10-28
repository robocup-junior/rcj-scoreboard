"""A sport's overview page, one view for every sport (``rescue:landing``, ``soccer:landing``).

What differs between sports lives in ``core.sports.SPORTS``, not here.
"""

import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Prefetch
from django.http import HttpResponse, JsonResponse
from django.views import View
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import Stage
from core.sports import SPORTS_BY_KEY, reorder_sports, stage_url, tool_links


class SportOverviewView(PublicOrMemberMixin, TemplateView):
    template_name = "sport/overview.html"
    sport = ""  # a League.Type value, set in the URLconf

    @property
    def capability_sport(self):
        return self.sport

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        slug = self.tournament.slug
        leagues = list(
            self.tournament.leagues.filter(league_type=self.sport)
            .order_by("order", "name")
            .annotate(team_count=Count("teams"))
            .prefetch_related(
                Prefetch("stages", queryset=Stage.objects.order_by("order"), to_attr="ordered")
            )
        )
        for league in leagues:
            caps = self.staff.caps(league)
            for stage in league.ordered:
                stage.url = stage_url(slug, league, stage, caps)
        sport = SPORTS_BY_KEY[self.sport]
        ctx["sport"] = sport
        ctx["tools"] = tool_links(sport, self.staff.caps(sport=self.sport), slug=slug)
        ctx["leagues"] = leagues
        return ctx


class SportOrderView(LoginRequiredMixin, View):
    """POST ``{"ordered_ids": [sport key, ...]}``: the sidebar's sport groups as dragged.

    Saved on the user, so the order follows them to every tournament and device.
    Answers 204, or 400 with an ``error`` code like ``core.views.ordering.ReorderMixin``.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            moved = json.loads(request.body.decode("utf-8")).get("ordered_ids")
        except json.JSONDecodeError, UnicodeDecodeError, AttributeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        if (
            not isinstance(moved, list)
            or not all(isinstance(key, str) and key in SPORTS_BY_KEY for key in moved)
            or len(moved) != len(set(moved))
        ):
            return JsonResponse({"error": "malformed_body"}, status=400)
        user = request.user
        user.nav_sport_order = reorder_sports(user.nav_sport_order, moved)
        user.save(update_fields=["nav_sport_order"])
        return HttpResponse(status=204)
