"""The "when can you help" fields of a person: the days they can come, and for each day the
whole day or a from-to time (``core.people.availability``). Shared by the volunteer application
and the person form staff use."""

import zoneinfo

from django import forms
from django.utils.translation import gettext as _

from core.calendar.hours import availability_days, day_label
from core.people.availability import day_picks, time_exists

DAYS_FIELD = "available_days"


class AvailabilityFieldsMixin:
    """``available_days`` (a tick per tournament day) and, per day, optional ``from_<date>`` /
    ``to_<date>`` times: a ticked day with no times is the whole day. The page draws one row per
    day (``people/_availability_times.html``: tick, then Whole day / From-to, then the times only
    for From-to). Not a pick list: a pick list cannot hold a choice and times per row."""

    availability_days: list = []
    _picks_before: dict = {}

    def add_availability_fields(self, tournament, person=None) -> None:
        self.availability_tz = zoneinfo.ZoneInfo(tournament.timezone)
        self.availability_days = availability_days(tournament)
        picks = day_picks(person) if person is not None and person.pk else {}
        self._picks_before = picks
        if picks:
            self.initial.update(availability_initial(picks))
        self.fields[DAYS_FIELD] = forms.MultipleChoiceField(
            required=False,
            widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
            label=_("Days you can help"),
            choices=[(day.isoformat(), day_label(day)) for day in self.availability_days],
            help_text=_("Tick the days you can come."),
        )
        for day in self.availability_days:
            for part, label in (("from", _("From on %(day)s")), ("to", _("To on %(day)s"))):
                self.fields[f"{part}_{day.isoformat()}"] = forms.TimeField(
                    required=False,
                    label=label % {"day": day_label(day)},
                    widget=forms.TimeInput(
                        format="%H:%M",
                        attrs={"type": "time", "class": "form-control form-control-sm"},
                    ),
                )

    @property
    def availability_names(self) -> set[str]:
        return {
            f"{part}_{day.isoformat()}" for day in self.availability_days for part in ("from", "to")
        }

    def availability_rows(self) -> list[dict]:
        """One row per tournament day: ``iso``, ``label``, its ``box`` (the day's tick) and its
        ``start`` and ``end`` time fields."""
        boxes = self[DAYS_FIELD].subwidgets
        return [
            {
                "iso": day.isoformat(),
                "label": day_label(day),
                "box": box,
                "start": self[f"from_{day.isoformat()}"],
                "end": self[f"to_{day.isoformat()}"],
            }
            for day, box in zip(self.availability_days, boxes, strict=True)
        ]

    def clean_availability(self, cleaned) -> None:
        """Times count only on a ticked day; a day has both times or none, from before to, each
        on the tournament's clock that day (not in the hour the clocks skip)."""
        ticked = set(cleaned.get(DAYS_FIELD) or [])
        for day in self.availability_days:
            iso = day.isoformat()
            names = (f"from_{iso}", f"to_{iso}")
            if iso not in ticked:
                for name in names:
                    self._errors.pop(name, None)
                    cleaned[name] = None
                continue
            start, end = (cleaned.get(name) for name in names)
            if any(name in self._errors for name in names) or (start is None and end is None):
                continue
            if start is None or end is None:
                self.add_error(names[start is not None], _("Give both times, or leave both empty."))
            elif skipped := [
                name
                for name, time in zip(names, (start, end), strict=True)
                if not time_exists(day, time, self.availability_tz)
            ]:
                for name in skipped:
                    self.add_error(
                        name, _("This time does not exist that day: the clocks go forward.")
                    )
            elif end <= start:
                self.add_error(names[1], _("The end must be after the start."))

    def availability_picks(self) -> dict:
        """``{day: None | (from, to)}`` of the ticked days, as cleaned."""
        ticked = set(self.cleaned_data.get(DAYS_FIELD) or [])
        return {
            day: (
                (
                    self.cleaned_data[f"from_{day.isoformat()}"],
                    self.cleaned_data[f"to_{day.isoformat()}"],
                )
                if self.cleaned_data.get(f"from_{day.isoformat()}")
                else None
            )
            for day in self.availability_days
            if day.isoformat() in ticked
        }

    def availability_changed_days(self) -> set:
        """The days whose pick differs from what the person had when the form was made: a person
        form saves only these, so a day with several windows survives an untouched save."""
        after = self.availability_picks()
        return {
            day
            for day in self.availability_days
            if after.get(day, "off") != self._picks_before.get(day, "off")
        }


def availability_initial(picks) -> dict:
    """The days and times of :func:`day_picks` as a form starts from them."""
    initial = {DAYS_FIELD: [day.isoformat() for day in picks]}
    for day, times in picks.items():
        if times:
            initial[f"from_{day.isoformat()}"], initial[f"to_{day.isoformat()}"] = times
    return initial
