"""When a volunteer arrives and leaves: asked in the application and on the bed page. "I don't
know yet" is an answer of its own, stored on the person (``arrival_unknown``)."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.datetime import localize_datetime_fields

TRAVEL_TIMES = ("arrival_at", "arrival_unknown", "departure_at", "departure_unknown")


def _unknown():
    return forms.BooleanField(
        required=False,
        label=_("I don't know yet"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


class TravelTimesMixin(forms.Form):
    """The two times, each with its "I don't know yet"."""

    arrival_at = forms.DateTimeField(required=False, label=_("Arrival"))
    arrival_unknown = _unknown()
    departure_at = forms.DateTimeField(required=False, label=_("Departure"))
    departure_unknown = _unknown()

    def localize_times(self, tournament) -> None:
        localize_datetime_fields(self, tournament, "arrival_at", "departure_at")

    def clean_times(self, data) -> None:
        """A time given wins over a box left ticked; the departure is after the arrival."""
        for name in ("arrival", "departure"):
            if data.get(f"{name}_at"):
                data[f"{name}_unknown"] = False
        arrival, departure = data.get("arrival_at"), data.get("departure_at")
        if arrival and departure and departure <= arrival:
            self.add_error("departure_at", _("The departure is after the arrival."))


def times_initial(person) -> dict:
    """The answers of ``person`` to show: one they never gave starts as "I don't know yet"."""
    initial = {}
    for name in ("arrival", "departure"):
        at = getattr(person, f"{name}_at", None)
        initial[f"{name}_at"] = at
        initial[f"{name}_unknown"] = at is None
    return initial
