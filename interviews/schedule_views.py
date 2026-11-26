"""The Schedule tab: tick interviews, rooms, days and a daily time window, preview where the
interviews would go (``interviews.schedule``), then save them as draft calendar items that the
calendar's own Publish makes visible. Mixing leagues spans several interviews, so this is a tab of
its own and not a button on an interview."""

from django import forms
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.hours import tournament_days
from core.models import Field, tournament_tz
from core.widgets import PickList
from interviews import schedule
from interviews.hub import InterviewsTabMixin
from interviews.models import Interview

FIELDS = ("interviews", "rooms", "days", "start", "end")


def _time_input():
    return forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300})


class ScheduleForm(forms.Form):
    interviews = forms.ModelMultipleChoiceField(
        queryset=Interview.objects.none(),
        widget=PickList(rows=6, noun="interviews selected"),
        label="Interviews",
        error_messages={"required": "Choose at least one interview."},
    )
    rooms = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="rooms selected"),
        label="Rooms",
    )
    days = forms.MultipleChoiceField(
        required=False, widget=PickList(rows=6, noun="days selected"), label="Days"
    )
    start = forms.TimeField(widget=_time_input(), label="From")
    end = forms.TimeField(widget=_time_input(), label="To")

    def __init__(self, *args, interviews, tournament, **kwargs):
        window = tournament.time_window()
        rooms = Field.objects.filter(tournament=tournament, group=Field.Group.ROOM).order_by(
            "name", "pk"
        )
        days = tournament_days(tournament)
        kwargs["initial"] = {
            "interviews": [i.pk for i in interviews],
            "rooms": [r.pk for r in rooms],
            "days": [d.isoformat() for d in days],
            "start": window.starts_at if window else "00:00",
            "end": window.ends_at if window else "23:55",
        }
        super().__init__(*args, **kwargs)
        self.fields["interviews"].queryset = (
            Interview.objects.filter(pk__in=[i.pk for i in interviews])
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name", "pk")
        )
        self.fields["interviews"].label_from_instance = lambda i: f"{i.name} · {i.league.abbrev}"
        self.fields["rooms"].queryset = rooms
        self.fields["days"].choices = [(d.isoformat(), f"{d:%a %d %b}") for d in days]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "The window must end after it starts.")
        return data


def _row(slot, tz):
    start, end = slot.start.astimezone(tz), slot.end.astimezone(tz)
    return {
        "slot": slot,
        "day": f"{start:%a %d %b}",
        "time": f"{start:%H:%M}-{end:%H:%M}",
        "teams": ", ".join(t.name for t in slot.teams),
    }


def _grids(slots, rooms, tz):
    """Per day, a row for each start time and a cell for each chosen room (its slot, or none)."""
    days: dict = {}
    for slot in slots:
        days.setdefault(slot.start.astimezone(tz).date(), []).append(slot)
    return [
        {
            "day": f"{day:%A %d %B}",
            "rows": [
                {
                    "time": f"{moment.astimezone(tz):%H:%M}",
                    "cells": [
                        next(
                            (
                                _row(s, tz)
                                for s in found
                                if s.start == moment and s.room.pk == room.pk
                            ),
                            None,
                        )
                        for room in rooms
                    ],
                }
                for moment in sorted({s.start for s in found})
            ],
        }
        for day, found in sorted(days.items())
    ]


def _also_text(plan) -> str:
    return (
        "Also re-planned: "
        + "; ".join(f"{name}, because it shares drafts with {other}" for name, other in plan.also)
        + "."
    )


class ScheduleView(TournamentLockedPostMixin, InterviewsTabMixin, TemplateView):
    """GET shows the form; GET with ``preview`` plans without saving; POST plans again from
    the same inputs and saves the drafts."""

    template_name = "interviews/schedule.html"
    active_tab = "schedule"

    def form(self, data=None):
        interviews = Interview.objects.filter(league__in=self.leagues()).select_related("league")
        return ScheduleForm(data, interviews=list(interviews), tournament=self.tournament)

    def plan(self, form, *, save):
        data = form.cleaned_data
        days = [d for d in tournament_days(self.tournament) if d.isoformat() in data["days"]]
        return schedule.run(
            self.tournament,
            list(data["interviews"]),
            list(data["rooms"]),
            days,
            data["start"],
            data["end"],
            save=save,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        previewing = "preview" in self.request.GET
        form = self.form(self.request.GET if previewing else None)
        ctx.update(form=form, schedule_url=self.url("interviews:schedule"))
        if previewing and form.is_valid():
            plan = self.plan(form, save=False)
            tz = tournament_tz(self.tournament)
            rooms = list(form.cleaned_data["rooms"])
            ctx.update(
                plan=plan,
                also=_also_text(plan) if plan.also else "",
                rows=[
                    _row(s, tz)
                    for s in sorted(plan.slots, key=lambda s: (s.start, s.room.name, s.room.pk))
                ],
                grids=_grids(plan.slots, rooms, tz),
                hidden=[(n, v) for n in FIELDS for v in form.data.getlist(n)],
            )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        form = self.form(request.POST)
        if not form.is_valid():
            messages.error(request, "; ".join(e for errors in form.errors.values() for e in errors))
            return redirect(self.url("interviews:schedule"))
        plan = self.plan(form, save=True)
        if plan.slots:
            count = len(plan.slots)
            messages.success(
                request,
                format_html(
                    'Saved {} calendar item{} as drafts. Publish {} on the <a href="{}">calendar</a>.',
                    count,
                    "" if count == 1 else "s",
                    "it" if count == 1 else "them",
                    reverse("tournament:calendar", kwargs={"slug": self.tournament.slug}),
                ),
            )
        if plan.also:
            messages.info(request, _also_text(plan))
        if plan.unplaced:
            messages.warning(
                request,
                f"{len(plan.unplaced)} could not be placed. Preview again to see why.",
            )
        return redirect(self.url("interviews:schedule"))
