"""The Schedule tab: tick interviews, rooms, days and a daily time window, preview where the
interviews would go (``interviews.schedule``) on the calendar, move them there, then save them
as draft calendar items that the calendar's own Publish makes visible. Mixing leagues spans
several interviews, so this is a tab of its own and not a button on an interview."""

import json

from django import forms
from django.contrib import messages
from django.http import JsonResponse, QueryDict
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.calendar.component import mini_context
from core.calendar.hours import tournament_days
from core.models import Field, tournament_tz
from core.team_events.service import TeamEventError
from core.web.widgets import PickList
from interviews import schedule
from interviews.hub import InterviewsTabMixin
from interviews.models import Interview

FIELDS = ("interviews", "rooms", "days", "start", "end", "replace")


def _time_input():
    return forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300})


class ScheduleForm(forms.Form):
    interviews = forms.ModelMultipleChoiceField(
        queryset=Interview.objects.none(),
        widget=PickList(rows=6, noun="interviews selected", label="Interviews"),
        label="Interviews",
        error_messages={"required": "Choose at least one interview."},
    )
    rooms = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="rooms selected", label="Rooms"),
        label="Rooms",
    )
    days = forms.MultipleChoiceField(
        required=False, widget=PickList(rows=6, noun="days selected", label="Days"), label="Days"
    )
    start = forms.TimeField(widget=_time_input(), label="From")
    end = forms.TimeField(widget=_time_input(), label="To")
    replace = forms.BooleanField(
        required=False,
        label="Replace already scheduled interviews",
        help_text="Off: interviews already on the calendar, draft or published, stay as they are "
        "and only the other teams are planned. On: every team is planned again; Preview lists "
        "what Schedule replaces.",
    )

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


def _also_text(plan) -> str:
    return (
        "Also re-planned: "
        + "; ".join(
            f"{name}, because it shares calendar items with {other}" for name, other in plan.also
        )
        + "."
    )


def _kept_text(kept) -> str:
    """The teams left alone because they already have an interview on the calendar (one entry
    per interview and team: a group of several teams is one calendar item)."""
    published = sum(1 for _, p in kept if p)
    drafts = len(kept) - published
    states = ", ".join(
        part
        for part in (
            f"{drafts} in a draft" if drafts else "",
            f"{published} published" if published else "",
        )
        if part
    )
    many = len(kept) != 1
    return (
        f"{len(kept)} team{'s' if many else ''} already {'have' if many else 'has'} an interview "
        f"on the calendar ({states}) and {'are' if many else 'is'} left as "
        f"{'they are' if many else 'it is'}: {', '.join(dict.fromkeys(n for n, _ in kept))}. "
        f"Tick “Replace already scheduled interviews” to plan {'them' if many else 'it'} again."
    )


def _minutes(moment) -> int:
    return moment.hour * 60 + moment.minute


class ScheduleView(TournamentLockedPostMixin, InterviewsTabMixin, TemplateView):
    """GET shows the form; GET with ``preview`` plans without saving and draws the plan on the
    calendar. POST with ``probe`` checks the slots the host moved there (JSON); POST without
    saves them as drafts."""

    template_name = "interviews/schedule.html"
    active_tab = "schedule"

    def form(self, data=None):
        interviews = Interview.objects.filter(league__in=self.leagues()).select_related("league")
        return ScheduleForm(data, interviews=list(interviews), tournament=self.tournament)

    def calendar(self, slots) -> dict:
        """The small calendar over every day of ``slots`` (as ``preview`` reads it)."""
        if not slots:
            return {}
        tz = tournament_tz(self.tournament)
        first = min(slots, key=lambda s: s.start)
        start, end = first.start.astimezone(tz), first.end.astimezone(tz)
        return mini_context(
            self.tournament,
            self.staff,
            day=start.date().isoformat(),
            days=sorted({s.start.astimezone(tz).date().isoformat() for s in slots}),
            start=_minutes(start),
            end=_minutes(end),
            held=[first.room.pk],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Preview writes and rolls back under the tournament lock, which an archive refuses.
        previewing = "preview" in self.request.GET and not self.tournament.is_archived
        form = self.form(self.request.GET if previewing else None)
        ctx.update(form=form, schedule_url=self.url("interviews:schedule"))
        if not (previewing and form.is_valid()):
            return ctx
        data = form.cleaned_data
        plan = schedule.preview(
            self.tournament,
            list(data["interviews"]),
            list(data["rooms"]),
            [d for d in tournament_days(self.tournament) if d.isoformat() in data["days"]],
            data["start"],
            data["end"],
            replace=data["replace"],
            calendar=self.calendar,
        )
        plan.slots.sort(key=lambda s: (s.start, s.room.name, s.room.pk))
        items = schedule.slots_json(self.tournament, plan.slots)
        ctx.update(
            plan.calendar,
            plan=plan,
            also=_also_text(plan) if plan.also else "",
            kept=_kept_text(plan.kept) if plan.kept else "",
            replaced_drafts=sum(1 for r in plan.replaced if not r["published"]),
            replaced_published=sum(1 for r in plan.replaced if r["published"]),
            rows=list(zip(plan.slots, items, strict=True)),
            items_json=json.dumps(items),
            hidden=[(n, v) for n in FIELDS for v in form.data.getlist(n)],
            # The calendar shows the rooms, other locations and the fields of the planned
            # interviews' sports (static/js/plan_preview.js reads ``groups``).
            plan_data={
                "items": items,
                "groups": [
                    "room",
                    "other",
                    *sorted({i.league.league_type for s in plan.slots for i in s.interviews}),
                ],
            },
        )
        return ctx

    def preview_url(self, data) -> str:
        """The preview of the same choices (where an error sends the host back)."""
        query = QueryDict(mutable=True)
        for name in FIELDS:
            query.setlist(name, data.getlist(name))
        query["preview"] = "1"
        if self.sport:
            query["sport"] = self.sport
        return reverse("interviews:schedule", kwargs={"slug": self.tournament.slug}) + (
            "?" + query.urlencode()
        )

    def locked_post(self, request, *args, **kwargs):
        probing = request.POST.get("probe") == "1"
        form = self.form(request.POST)
        if not form.is_valid():
            text = "; ".join(e for errors in form.errors.values() for e in errors)
            if probing:
                return JsonResponse({"error": text}, status=400)
            messages.error(request, text)
            return redirect(self.url("interviews:schedule"))
        data = form.cleaned_data
        try:
            slots = schedule.apply(
                self.tournament,
                list(data["interviews"]),
                request.POST.get("items", ""),
                replace=data["replace"],
                save=not probing,
            )
        except (schedule.PlanError, TeamEventError) as exc:
            if probing:
                return JsonResponse({"error": str(exc)}, status=400)
            messages.error(request, str(exc))
            return redirect(self.preview_url(request.POST))
        if probing:
            return JsonResponse({"items": schedule.slots_json(self.tournament, slots)})
        count = len(slots)
        messages.success(
            request,
            format_html(
                'Saved {} interview{} as draft calendar items. Publish {} on the <a href="{}">'
                "calendar</a>.",
                count,
                "" if count == 1 else "s",
                "it" if count == 1 else "them",
                reverse("tournament:calendar", kwargs={"slug": self.tournament.slug}),
            ),
        )
        return redirect(self.url("interviews:schedule"))
