"""Small shared rules for Rescue preparation, scheduling and result entry."""

import re

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import tournament_tz


def natural_name_key(value):
    name = value.name if hasattr(value, "name") else value
    return tuple(
        (1, int(part)) if part.isdigit() else (0, part.casefold())
        for part in re.split(r"(\d+)", name)
    )


class RunTimeField(forms.CharField):
    """Accept stopwatch time, keeping integer seconds for existing callers."""

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Run time (mm:ss)")
        kwargs.setdefault(
            "widget", forms.TextInput(attrs={"placeholder": "00:00", "inputmode": "text"})
        )
        super().__init__(**kwargs)

    def to_python(self, value):
        value = super().to_python(value).strip()
        if not value:
            return 0
        if len(value) > 16:
            raise ValidationError("Enter a run time as minutes:seconds.")
        if re.fullmatch(r"\d+", value):
            return int(value)
        match = re.fullmatch(r"(\d+):([0-5]\d)", value)
        if not match:
            raise ValidationError("Enter minutes:seconds, for example 02:35 (seconds 00-59).")
        return int(match[1]) * 60 + int(match[2])

    def prepare_value(self, value):
        if isinstance(value, int):
            return f"{value // 60:02d}:{value % 60:02d}"
        return value


def run_time_limit(stage, map_):
    from rescue.judging import SIMULATION_MAX_TIME_SECONDS

    return map_.duration_seconds if map_ else SIMULATION_MAX_TIME_SECONDS


def validate_run_time(seconds, stage, map_):
    limit = run_time_limit(stage, map_)
    if seconds > limit:
        raise ValidationError(f"Run time cannot exceed {limit // 60:02d}:{limit % 60:02d}.")


def validate_tournament_date(start, tournament):
    if start is None:
        return
    day = timezone.localtime(start, tournament_tz(tournament)).date()
    if not tournament.start_date <= day <= tournament.end_date:
        raise ValidationError(
            f"Run start must be within the tournament dates "
            f"({tournament.start_date} to {tournament.end_date}, {tournament.timezone})."
        )


class JudgeCompletionForm(forms.Form):
    time_seconds = RunTimeField(required=False)
    team_confirmed = forms.BooleanField(required=False, label="Team confirms this result")
    referee_confirmed = forms.BooleanField(required=False, label="Referee confirms this result")

    def __init__(self, *args, run, signing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.run = run
        self.fields["time_seconds"].initial = run.time_seconds
        limit = run_time_limit(run.stage, run.map)
        self.fields["time_seconds"].help_text = f"Maximum {limit // 60:02d}:{limit % 60:02d}."
        if signing:
            self.fields["team_confirmed"].required = True
            self.fields["referee_confirmed"].required = True

    def clean_time_seconds(self):
        value = self.cleaned_data["time_seconds"]
        validate_run_time(value, self.run.stage, self.run.map)
        return value
