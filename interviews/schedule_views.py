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
from django.utils.formats import date_format
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext, pgettext_lazy
from django.views.generic import TemplateView

from core.calendar.component import plan_calendar
from core.calendar.hours import tournament_days
from core.mixins import TournamentLockedPostMixin
from core.models import Field
from core.team_events.service import TeamEventError
from core.web.widgets import PickList
from interviews import schedule
from interviews.hub import InterviewsTabMixin
from interviews.models import Interview

FIELDS = ("interviews", "rooms", "days", "start", "end", "replace")


def _time_input():
    return forms.TimeInput(format="%H:%M", attrs={"type": "time"})


class ScheduleForm(forms.Form):
    interviews = forms.ModelMultipleChoiceField(
        queryset=Interview.objects.none(),
        widget=PickList(
            rows=6,
            noun=pgettext_lazy("after a number", "interviews selected"),
            label=gettext_lazy("Interviews"),
        ),
        label=gettext_lazy("Interviews"),
        error_messages={"required": gettext_lazy("Choose at least one interview.")},
    )
    rooms = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        widget=PickList(
            rows=6,
            noun=pgettext_lazy("after a number", "rooms selected"),
            label=gettext_lazy("Rooms"),
        ),
        label=gettext_lazy("Rooms"),
    )
    days = forms.MultipleChoiceField(
        required=False,
        widget=PickList(
            rows=6,
            noun=pgettext_lazy("after a number", "days selected"),
            label=gettext_lazy("Days"),
        ),
        label=gettext_lazy("Days"),
    )
    start = forms.TimeField(widget=_time_input(), label=pgettext_lazy("time", "From"))
    end = forms.TimeField(widget=_time_input(), label=pgettext_lazy("time", "To"))
    replace = forms.BooleanField(
        required=False,
        label=gettext_lazy("Replace already scheduled interviews"),
        help_text=gettext_lazy(
            "Off: interviews already on the calendar, draft or published, stay as they are "
            "and only the other teams are planned. On: every team is planned again; Preview lists "
            "what Schedule replaces."
        ),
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
        day_format = pgettext("date format", "D j M")
        self.fields["days"].choices = [(d.isoformat(), date_format(d, day_format)) for d in days]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", _("The window must end after it starts."))
        return data


def _also_text(plan) -> str:
    return _("Also re-planned: %(interviews)s.") % {
        "interviews": "; ".join(
            _("%(name)s, because it shares calendar items with %(other)s")
            % {"name": name, "other": other}
            for name, other in plan.also
        )
    }


def _kept_text(kept) -> str:
    """The teams left alone because they already have an interview on the calendar (one entry
    per interview and team: a group of several teams is one calendar item)."""
    published = sum(1 for _name, p in kept if p)
    drafts = len(kept) - published
    states = ", ".join(
        part
        for part in (
            _("%(count)s in a draft") % {"count": drafts} if drafts else "",
            _("%(count)s published") % {"count": published} if published else "",
        )
        if part
    )
    return ngettext(
        "%(count)s team already has an interview on the calendar (%(states)s) and is left as it "
        "is: %(teams)s. Tick “Replace already scheduled interviews” to plan it again.",
        "%(count)s teams already have an interview on the calendar (%(states)s) and are left as "
        "they are: %(teams)s. Tick “Replace already scheduled interviews” to plan them again.",
        len(kept),
    ) % {
        "count": len(kept),
        "states": states,
        "teams": ", ".join(dict.fromkeys(name for name, _published in kept)),
    }


class ScheduleView(TournamentLockedPostMixin, InterviewsTabMixin, TemplateView):
    """GET shows the form; GET with ``preview`` plans without saving and draws the plan on the
    calendar. POST with ``probe`` checks the slots the host moved there (JSON); POST without
    saves them as drafts."""

    template_name = "interviews/schedule.html"
    active_tab = "schedule"

    def form(self, data=None):
        interviews = Interview.objects.filter(league__in=self.leagues()).select_related("league")
        return ScheduleForm(data, interviews=list(interviews), tournament=self.tournament)

    def calendar(self, slots, without) -> dict:
        """The small calendar over every day of ``slots`` (as ``preview`` reads it)."""
        spans = [(s.start, s.end, s.room) for s in slots]
        return plan_calendar(self.tournament, self.staff, spans, without=without)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # An archived tournament takes no new calendar items, so there is nothing to plan.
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
                ngettext(
                    "Saved {count} interview as draft calendar items. Publish it on the "
                    '<a href="{url}">calendar</a>.',
                    "Saved {count} interviews as draft calendar items. Publish them on the "
                    '<a href="{url}">calendar</a>.',
                    count,
                ),
                count=count,
                url=reverse("tournament:calendar", kwargs={"slug": self.tournament.slug}),
            ),
        )
        return redirect(self.url("interviews:schedule"))
