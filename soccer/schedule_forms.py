"""Small forms for time/field/referee edits and atomic batch shifts."""

import datetime
import zoneinfo

from django import forms

from core.forms.datetime import TournamentDateTimeField
from core.models import Field
from core.numbering import natural_name_key
from soccer.grid import is_five_minute_mark
from soccer.importance import IMPORTANT_AT, MANUAL_IMPORTANT, MANUAL_NORMAL
from soccer.models import Referee
from soccer.schedule_changes import KEEP_SLOT


def table_label(field) -> str:
    """ "Table 5 · 1v1" for a typed table, the bare name for "other"."""
    parts = [] if field.table_type == "other" else [field.get_table_type_display()]
    if field.is_test:
        parts.append("test table")
    return " \u00b7 ".join([field.name, *parts])


class MatchScheduleForm(forms.Form):
    version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    scheduled_start = TournamentDateTimeField(label="Time")
    field = forms.ModelChoiceField(queryset=None)
    slot_minutes = forms.IntegerField(
        min_value=1,
        max_value=1440,
        required=False,
        label="Slot length for this match (minutes)",
        help_text="Blank uses the league's slot length. A longer slot keeps the field and teams busy for longer.",
    )
    importance = forms.ChoiceField(
        required=False,
        label="Importance",
        choices=[("", "Automatic"), ("normal", "Normal"), ("important", "Important")],
        help_text=(
            "Automatic: knockout matches, and league matches that can still decide who "
            "qualifies, count as important. Important matches get more and more experienced "
            "referees."
        ),
    )
    referees = forms.ModelMultipleChoiceField(
        queryset=Referee.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Optional for manual scheduling. Selected referees must be available and eligible.",
    )

    def __init__(self, *args, match, can_manage_referees=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.match = match
        tournament = match.stage.league.tournament
        self.fields["scheduled_start"].tournament_timezone = zoneinfo.ZoneInfo(tournament.timezone)
        self.fields[
            "scheduled_start"
        ].help_text = f"Local time in {tournament.timezone}, in steps of 5 minutes."
        self.fields["scheduled_start"].widget.attrs["step"] = 300
        # The same rule as the Fields page and auto-place.
        # Every table of the tournament is offered (decision Q3, 2026-11-05): one that does not
        # serve this league is marked, and choosing it asks for a red confirmation, not a refusal.
        league = match.stage.league
        usable = {f.pk for f in Field.usable_by(league)}
        fields = sorted(
            Field.objects.filter(tournament_id=league.tournament_id), key=natural_name_key
        )
        self.fields["field"].queryset = Field.objects.filter(pk__in=[f.pk for f in fields])
        self.fields["field"].choices = [
            ("", "---------"),
            *(
                (
                    f.pk,
                    table_label(f)
                    + ("" if f.pk in usable else f" (does not serve {league.abbrev})"),
                )
                for f in fields
            ),
        ]
        self.fields["referees"].queryset = tournament.referees.all()
        self.fields["referees"].disabled = not can_manage_referees
        self.initial.update(
            version=match.version,
            scheduled_start=match.scheduled_start,
            field=match.field_id,
            slot_minutes=_whole_minutes(match.duration),
            importance=_importance_choice(match.importance_override),
            referees=[assignment.referee_id for assignment in match.match_referees.all()],
        )
        # Prefixes make repeated quick editors accessible without duplicate input IDs.
        self.auto_id = f"id_{match.pk}_%s"

    def clean_scheduled_start(self):
        value = self.cleaned_data["scheduled_start"]
        if value == self.match.scheduled_start:
            return value  # existing unaligned times stay valid; only changes are checked
        tz = zoneinfo.ZoneInfo(self.match.stage.league.tournament.timezone)
        if not is_five_minute_mark(value.astimezone(tz)):
            raise forms.ValidationError(
                "Start times move in steps of 5 minutes (for example 10:05 or 10:10)."
            )
        return value

    def clean_importance(self):
        if self.add_prefix("importance") not in self.data:
            return KEEP_SLOT
        choice = self.cleaned_data["importance"]
        current = self.match.importance_override
        if choice == _importance_choice(current):
            return current  # untouched: keep a finer value set elsewhere
        return {"": None, "normal": MANUAL_NORMAL, "important": MANUAL_IMPORTANT}[choice]

    def clean_slot_minutes(self):
        if self.add_prefix("slot_minutes") not in self.data:
            return KEEP_SLOT
        minutes = self.cleaned_data["slot_minutes"]
        if (
            minutes is not None
            and self.match.duration is not None
            and minutes == _whole_minutes(self.match.duration)
        ):
            return self.match.duration  # untouched: keep a stored sub-minute value
        return None if minutes is None else datetime.timedelta(minutes=minutes)


def _importance_choice(value):
    if value is None:
        return ""
    return "important" if value >= IMPORTANT_AT else "normal"


def _whole_minutes(duration):
    return None if duration is None else max(1, round(duration.total_seconds() / 60))


class ShiftMinutesForm(forms.Form):
    minutes = forms.IntegerField(
        min_value=-1440,
        max_value=1440,
        label="Shift selected matches by (minutes)",
        help_text=(
            "Use a negative number to start earlier. A result that is not on the 5-minute "
            "grid asks you to confirm. All selected matches move together or none do."
        ),
    )

    def clean_minutes(self):
        value = self.cleaned_data["minutes"]
        if not value:
            raise forms.ValidationError("Enter a nonzero number of minutes.")
        return value


class TableSwapForm(forms.Form):
    """ "Move the remaining matches from table X to table Y, from a time on" (R12)."""

    source = forms.ModelChoiceField(queryset=Field.objects.none(), label="Broken table")
    target = forms.ModelChoiceField(queryset=Field.objects.none(), label="Use this table instead")
    since = TournamentDateTimeField(label="From")
    availability = forms.ChoiceField(
        label="Playing times",
        choices=[
            ("move", "Move the broken table's playing times from then on to the other table"),
            ("copy", "Copy them to the other table and keep them on the broken one"),
            ("none", "Leave all playing times as they are"),
        ],
        widget=forms.RadioSelect,
        initial="move",
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        tables = sorted(tournament.fields.all(), key=natural_name_key)
        queryset = Field.objects.filter(pk__in=[f.pk for f in tables])
        choices = [("", "---------"), *((f.pk, table_label(f)) for f in tables)]
        for name in ("source", "target"):
            self.fields[name].queryset = queryset
            self.fields[name].choices = choices
        self.fields["since"].tournament_timezone = zoneinfo.ZoneInfo(tournament.timezone)
        self.fields["since"].help_text = f"Local time in {tournament.timezone}."

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("source")
            and cleaned.get("target")
            and cleaned["source"].pk == cleaned["target"].pk
        ):
            self.add_error("target", "Choose a different table than the broken one.")
        return cleaned
