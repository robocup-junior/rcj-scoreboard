"""The old scheduling pages: a match and a stage are scheduled on the calendar now."""

from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from soccer.views.match_edit import MatchMixin


def schedule_url(match):
    """Where a match is scheduled: the tournament calendar with the match selected (its day
    shown, the match scrolled into view and its panel open)."""
    url = reverse("tournament:calendar", kwargs={"slug": match.stage.league.tournament.slug})
    return f"{url}?select=match:{match.pk}"


def stage_schedule_url(stage):
    """Where a stage's schedule is worked on: the calendar on its fixtures page."""
    return (
        reverse(
            "tournament:entry_list",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
        + "#fx-calendar"
    )


class MatchScheduleView(MatchMixin, CapabilityRequiredMixin, View):
    """The old Schedule Match page. A match is scheduled on the calendar: moving it changes its
    time and field, its panel holds the Important value and Schedule automatically (SSC-065).
    The page sends everyone there with the match selected."""

    required_caps = Cap.SCHEDULE_EDIT
    match_select_related = ("stage__league__tournament",)

    def capability_league(self):
        return self.get_match().stage.league

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.stage.league_app != "soccer":
            raise Http404
        return redirect(schedule_url(match))

    def post(self, request, *args, **kwargs):
        return self.get(request, *args, **kwargs)


class StageScheduleView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """The old stage schedule page. Its batch box and per-row editors are gone: selecting
    matches and dragging them on the calendar replaces them (CONCEPT2-3 b), so the page sends
    everyone to the fixtures page's calendar."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))

    def post(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))
