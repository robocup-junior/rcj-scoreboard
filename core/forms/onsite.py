"""The check-in point form (Shape 6): a tournament's point, or one of the site's defaults (no
tournament: no day to pick)."""

import datetime

from django import forms

from core.calendar.hours import availability_days, day_label
from core.concurrency import ModelForm
from core.people.onsite_models import CheckinPoint
from core.web.widgets import PickList


class CheckinPointForm(ModelForm):
    day = forms.TypedChoiceField(
        required=False,
        coerce=datetime.date.fromisoformat,
        empty_value=None,
        label="Day",
        help_text="For a point checked in once: the day it is on. Any day: empty.",
        widget=PickList(single=True, label="Day"),
    )

    class Meta:
        model = CheckinPoint
        fields = ("name", "daily", "day")

    def __init__(self, *args, points, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        #: The list the point is in (the tournament's or the site's), for the name check.
        self.points = points
        if tournament is None:
            del self.fields["day"]
        else:
            self.fields["day"].choices = [
                ("", "Any day"),
                *((day.isoformat(), day_label(day)) for day in availability_days(tournament)),
            ]
            if self.instance.day:
                self.initial["day"] = self.instance.day.isoformat()
        self.fields["daily"].widget.attrs["class"] = "form-check-input"
        self.fields["name"].widget.attrs["class"] = "form-control"

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        others = self.points.exclude(pk=self.instance.pk)
        if others.filter(name__iexact=name).exists():
            raise forms.ValidationError(f"There is a point named {name} already.")
        return name

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("daily"):
            cleaned["day"] = None  # a point of every day is on no one day
        moved = {"daily", "day"} & set(self.changed_data)
        if moved and not self.errors and self.instance.pk and self.instance.checkins.exists():
            raise forms.ValidationError(
                f"{self.instance.name} has check-ins, so it keeps its days. Add a new point instead."
            )
        return cleaned
