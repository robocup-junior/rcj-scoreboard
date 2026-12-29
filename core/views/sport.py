"""A sport's overview page, one view for every sport (``rescue:landing``, ``onstage:landing``,
``soccer:landing``).

What differs between sports lives in ``core.sports.SPORTS``, not here.
"""

import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.i18n import choice
from core.mixins import PublicOrMemberMixin
from core.roles import Cap
from core.sports import (
    SPORTS_BY_KEY,
    STAGES_PREFETCH,
    link_stages,
    reorder_sports,
    tool_links,
)
from soccer.views.standings import shown_stages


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
            .prefetch_related(STAGES_PREFETCH)
        )
        # Anyone without a stage page of their own (the public, reviewers, inspectors, ...): a
        # stage with results links the league's full standings.
        others = []
        for league in leagues:
            league_caps = self.staff.caps(league)
            if Cap.LEAGUE_CONFIGURE in league_caps or Cap.SCHEDULE_VIEW in league_caps:
                link_stages(slug, league, league_caps)
            else:
                others.append(league)
        shown = shown_stages(others)
        for league in others:
            full = reverse(
                "soccer:league_standings", kwargs={"slug": slug, "abbrev": league.abbrev}
            )
            shown_pks = {stage.pk for stage in shown[league.pk]}
            for stage in league.nav_stages:
                stage.nav_url = full if stage.pk in shown_pks else None
        sport = SPORTS_BY_KEY[self.sport]
        ctx["sport"] = sport
        caps = self.staff.caps(sport=self.sport)
        if Cap.LEAGUE_CONFIGURE in caps or any(
            tool.cap in caps for tool in sport.tools if tool.cap
        ):
            choice.keep_english(self.request)  # the tools of the staff are not translated yet
        tools = tool_links(sport, caps, slug=slug, leagues=leagues)
        if Cap.REFEREES_MANAGE not in caps:
            # The public and roles below committee: the roster stays in the sidebar of who needs it.
            referees = reverse("tournament:referee_list", kwargs={"slug": slug})
            tools = [tool for tool in tools if tool.url != referees]
        ctx["tools"] = tools
        ctx["can_manage_leagues"] = Cap.LEAGUE_CONFIGURE in caps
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
