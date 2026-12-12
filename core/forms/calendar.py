"""The calendar's Hours form: one painted range over one or more tables, or an undo (#370)."""

import datetime
import json

from django import forms

from core.calendar.availability import MODES
from core.calendar.hours import day_label

_TIME = ["%H:%M", "%H:%M:%S"]
RESTORE = "restore"


class _IdList(forms.MultipleChoiceField):
    """Table ids sent as repeated ``fields`` values."""

    def valid_value(self, value):
        return str(value).isdigit() and int(value) > 0


class CalendarPaintForm(forms.Form):
    fields = _IdList(required=True, label="Fields")
    mode = forms.ChoiceField(
        choices=[("available", "Open"), ("unavailable", "Closed"), (RESTORE, "Undo")],
        initial="available",
    )
    dates = forms.MultipleChoiceField(required=False, label="Days")
    start = forms.TimeField(input_formats=_TIME, label="From", required=False)
    end = forms.TimeField(input_formats=_TIME, label="To", required=False)
    #: ``{table id: digest}``: what each table looked like when the page was loaded.
    digests = forms.CharField(max_length=4000)
    #: Undo only: ``{table id: {date: [[start, end], ...] | null}}``, the hours to put back
    #: (``null``: the day was not decided and follows the default again).
    snapshot = forms.CharField(required=False, max_length=200000)

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        days = [
            tournament.start_date + datetime.timedelta(days=n)
            for n in range((tournament.end_date - tournament.start_date).days + 1)
        ]
        self.fields["dates"].choices = [(d.isoformat(), day_label(d)) for d in days]

    def clean_mode(self):
        mode = self.cleaned_data["mode"]
        if mode != RESTORE and mode not in MODES:
            raise forms.ValidationError("Choose open or closed.")
        return mode

    def clean_digests(self):
        try:
            value = json.loads(self.cleaned_data["digests"])
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise forms.ValidationError("The field digests are missing.")
        return {str(k): str(v) for k, v in value.items()}

    def clean_snapshot(self):
        raw = self.cleaned_data.get("snapshot")
        if not raw:
            return {}
        try:
            value = json.loads(raw)
            return {
                str(pk): {
                    datetime.date.fromisoformat(day): None
                    if spans is None
                    else [
                        (
                            datetime.time.fromisoformat(a),
                            datetime.time.fromisoformat(b),
                        )
                        for a, b in spans
                    ]
                    for day, spans in days.items()
                }
                for pk, days in value.items()
            }
        except ValueError, TypeError, AttributeError:
            raise forms.ValidationError("The hours to put back are not readable.") from None

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("mode")
        cleaned["fields"] = sorted({int(v) for v in cleaned.get("fields", ())})
        if mode == RESTORE:
            if not cleaned.get("snapshot"):
                self.add_error("snapshot", "There is nothing to put back.")
            return cleaned
        start, end = cleaned.get("start"), cleaned.get("end")
        for name, value in (("start", start), ("end", end)):
            if value is None and name not in self.errors:
                self.add_error(name, "This field is required.")
            elif value is not None and (value.minute % 5 or value.second):
                self.add_error(name, "Use steps of 5 minutes.")
        if start and end and end <= start:
            self.add_error("end", "The end must be after the start.")
        if not cleaned.get("dates") and "dates" not in self.errors:
            self.add_error("dates", "Choose at least one day.")
        if "dates" in cleaned:
            cleaned["dates"] = sorted(datetime.date.fromisoformat(d) for d in cleaned["dates"])
        return cleaned
