"""The calendar's paint form: one painted range on one table's playing times (#370)."""

import datetime

from django import forms

from core.availability import MODES

_TIME = ["%H:%M", "%H:%M:%S"]


class CalendarPaintForm(forms.Form):
    field = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    mode = forms.ChoiceField(
        choices=[("available", "Available (playing)"), ("unavailable", "Not available")],
        widget=forms.RadioSelect,
        initial="available",
    )
    dates = forms.MultipleChoiceField(required=True, label="Days")
    start = forms.TimeField(
        input_formats=_TIME,
        label="From",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300}),
    )
    end = forms.TimeField(
        input_formats=_TIME,
        label="To",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300}),
    )
    digest = forms.CharField(max_length=64, widget=forms.HiddenInput)

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        days = [
            tournament.start_date + datetime.timedelta(days=n)
            for n in range((tournament.end_date - tournament.start_date).days + 1)
        ]
        self.fields["dates"].choices = [(d.isoformat(), f"{d:%a %-d %b}") for d in days]

    def clean_mode(self):
        mode = self.cleaned_data["mode"]
        if mode not in MODES:
            raise forms.ValidationError("Choose available or not available.")
        return mode

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        for name in ("start", "end"):
            value = cleaned.get(name)
            if value is not None and (value.minute % 5 or value.second):
                self.add_error(name, "Use steps of 5 minutes.")
        if start and end and end <= start:
            self.add_error("end", "The end must be after the start.")
        if "dates" in cleaned:
            cleaned["dates"] = sorted(datetime.date.fromisoformat(d) for d in cleaned["dates"])
        return cleaned
