"""Wall-clock form inputs interpreted in an explicit tournament timezone."""

from django import forms
from django.utils import timezone


class TournamentDateTimeField(forms.DateTimeField):
    def __init__(self, *args, **kwargs):
        self.tournament_timezone = None
        kwargs.setdefault(
            "widget", forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"})
        )
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        with timezone.override(self.tournament_timezone):
            return super().to_python(value)

    def prepare_value(self, value):
        with timezone.override(self.tournament_timezone):
            return super().prepare_value(value)
