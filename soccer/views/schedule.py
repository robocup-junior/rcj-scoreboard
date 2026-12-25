"""The scheduling addresses of a match and a stage: both are scheduled on the calendar."""

from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from soccer.views.match_edit import MatchCapabilityMixin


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


class MatchScheduleView(MatchCapabilityMixin, View):
    """A match is scheduled on the calendar: the address sends everyone there with the match
    selected."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.stage.league_app != "soccer":
            raise Http404
        return redirect(schedule_url(match))

    def post(self, request, *args, **kwargs):
        return self.get(request, *args, **kwargs)


class StageScheduleView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """A stage is scheduled on the calendar of its fixtures page: the address sends everyone
    there."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))

    def post(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))
