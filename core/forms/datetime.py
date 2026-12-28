"""Wall-clock form inputs interpreted in an explicit tournament timezone."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext as _

#: ``datetime-local`` widgets post ``2026-07-01T23:59``; the other two are
#: accepted for hand-written/CSV-style input.
DATETIME_LOCAL_INPUT_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]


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


def localize_datetime_fields(form, tournament, *names):
    """Swap each named ``DateTimeField`` of ``form`` for a ``TournamentDateTimeField`` in the
    tournament's timezone (parsing posted values and showing initial values there), rendered as a
    ``datetime-local`` input, and label it with the zone."""
    from core.models import tournament_tz

    tz = tournament_tz(tournament)
    for name in names:
        old = form.fields[name]
        field = TournamentDateTimeField(
            required=old.required,
            label=old.label,
            initial=old.initial,
            input_formats=DATETIME_LOCAL_INPUT_FORMATS,
            help_text=_("Time zone: %(zone)s.") % {"zone": tz.key},
        )
        field.tournament_timezone = tz
        form.fields[name] = field
