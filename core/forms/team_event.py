"""Forms for team events (#435). They validate and offer choices; every write is a service
call in ``core.team_events`` (tournament lock, archive re-check, audit)."""

import datetime
import zoneinfo

from django import forms
from django.db.models import Q

from core.forms.datetime import TournamentDateTimeField
from core.models import Field, StaffGrant, Team, TournamentMembership, User, Volunteer
from core.numbering import natural_name_key
from core.team_event_models import TeamEvent
from core.widgets import SelectListMultiple


def _team_label(team) -> str:
    return f"{team.league.abbrev} · {team.name}"


class _TeamChoice(forms.ModelMultipleChoiceField):
    widget = SelectListMultiple

    def label_from_instance(self, obj):
        return _team_label(obj)


def staff_users_for(tournament):
    """People with an account who hold a role or host seat here, or volunteer here (a referee with a login is
    offered through the referee list instead)."""
    ids = set(StaffGrant.objects.filter(tournament=tournament).values_list("user_id", flat=True))
    ids |= set(
        TournamentMembership.objects.filter(tournament=tournament).values_list("user_id", flat=True)
    )
    ids |= set(
        Volunteer.objects.filter(tournament=tournament, user__isnull=False).values_list(
            "user_id", flat=True
        )
    )
    return User.objects.filter(pk__in=ids).order_by("email")


class _EventFormBase(forms.Form):
    """Shared choices: tables, referees and users of this tournament."""

    def _setup_common(self, tournament, leagues):
        self.tournament = tournament
        self.tz = zoneinfo.ZoneInfo(tournament.timezone)
        for name in ("starts_at", "ends_at", "start"):
            if name in self.fields:
                self.fields[name].tournament_timezone = self.tz
                self.fields[name].help_text = f"Local time in {tournament.timezone}."
        self.fields["field"].queryset = Field.objects.filter(tournament=tournament)
        self.fields["field"].choices = [
            ("", "No table"),
            *((f.pk, f.name) for f in sorted(tournament.fields.all(), key=natural_name_key)),
        ]
        from soccer.models import Referee

        self.fields["staff_referees"].queryset = Referee.objects.filter(
            tournament=tournament, active=True
        ).order_by("last_name", "first_name")
        self.fields["staff_users"].queryset = staff_users_for(tournament)
        self.fields["teams"].queryset = (
            Team.objects.filter(league__in=leagues)
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name")
        )
        if "leagues" in self.fields:
            self.fields["leagues"].queryset = tournament.leagues.filter(
                pk__in=[lg.pk for lg in leagues]
            )

    def clean_reminder_lead_minutes(self):
        value = self.cleaned_data.get("reminder_lead_minutes")
        if value is not None and value > 24 * 60:
            raise forms.ValidationError("At most a day (1440 minutes) before.")
        return value


class TeamEventForm(_EventFormBase):
    name = forms.CharField(max_length=120)
    kind = forms.ChoiceField(choices=TeamEvent.Kind.choices, initial=TeamEvent.Kind.INTERVIEW)
    starts_at = TournamentDateTimeField()
    ends_at = TournamentDateTimeField()
    place = forms.CharField(
        max_length=120,
        required=False,
        help_text="Free text, e.g. Room B. Leave empty when the event uses a table.",
    )
    field = forms.ModelChoiceField(
        queryset=Field.objects.none(),
        required=False,
        label="Table",
        help_text="Only when the event holds a table that games use: it is then busy.",
    )
    leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Every team of these leagues, including teams added later.",
    )
    teams = _TeamChoice(
        queryset=Team.objects.none(),
        required=False,
        help_text="Single teams, besides the leagues above.",
    )
    staff_referees = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        label="Referees running it",
        help_text="Linked referees see this on their own schedule.",
    )
    staff_users = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        label="Other people running it",
        help_text="People with an account here; they see it on their own schedule.",
    )
    staff = forms.CharField(
        max_length=200,
        required=False,
        label="Staff note",
        help_text="An extra label for staff only. Never shown to teams or the public.",
    )
    visibility = forms.ChoiceField(
        choices=TeamEvent.Visibility.choices,
        initial=TeamEvent.Visibility.INTERNAL,
        help_text="Internal events block teams and tables but nobody outside staff sees them.",
    )
    status = forms.ChoiceField(
        choices=TeamEvent.Status.choices, initial="scheduled", required=False
    )
    reminder_lead_minutes = forms.IntegerField(
        required=False,
        min_value=0,
        label="Remind teams (minutes before)",
        help_text="Leave empty for the tournament's default.",
    )

    def __init__(self, *args, tournament, leagues, can_global, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_global = can_global
        self.event = event
        self._setup_common(tournament, leagues)
        self.fields["staff_referees"].widget = forms.SelectMultiple()
        self.fields["staff_users"].widget = forms.SelectMultiple()
        if event is None:
            self.fields["status"].widget = forms.HiddenInput()
            self.initial.setdefault(
                "starts_at",
                datetime.datetime.combine(tournament.start_date, datetime.time(9), tzinfo=self.tz),
            )
            self.initial.setdefault(
                "ends_at", self.initial["starts_at"] + datetime.timedelta(minutes=15)
            )

    def clean(self):
        cleaned = super().clean()
        starts, ends = cleaned.get("starts_at"), cleaned.get("ends_at")
        if starts and ends and ends <= starts:
            self.add_error("ends_at", "The event must end after it starts.")
        if (
            not self.can_global
            and "teams" not in self.errors
            and "leagues" not in self.errors
            and not cleaned.get("leagues")
            and not cleaned.get("teams")
        ):
            self.add_error(
                "leagues", "Choose the leagues or teams: only hosts can add an event for nobody."
            )
        return cleaned

    def service_data(self) -> dict:
        data = {k: v for k, v in self.cleaned_data.items()}
        data["leagues"] = list(data.get("leagues") or [])
        data["teams"] = list(data.get("teams") or [])
        data["staff_referees"] = list(data.get("staff_referees") or [])
        data["staff_users"] = list(data.get("staff_users") or [])
        data["field"] = data.get("field") or None
        data["status"] = data.get("status") or TeamEvent.Status.SCHEDULED
        return data


class SeriesForm(_EventFormBase):
    name = forms.CharField(
        max_length=100,
        help_text="Each slot is named 'name: team', e.g. Interview: Team Alpha.",
    )
    kind = forms.ChoiceField(choices=TeamEvent.Kind.choices, initial=TeamEvent.Kind.INTERVIEW)
    leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Every team of these leagues gets a slot.",
    )
    teams = _TeamChoice(
        queryset=Team.objects.none(),
        required=False,
        help_text="Single teams, besides the leagues above.",
    )
    start = TournamentDateTimeField(label="First slot starts")
    slot_minutes = forms.IntegerField(min_value=1, max_value=480, initial=15, label="Slot length")
    gap_minutes = forms.IntegerField(
        min_value=0, max_value=240, initial=0, label="Gap between slots"
    )
    place = forms.CharField(max_length=120, required=False)
    field = forms.ModelChoiceField(queryset=Field.objects.none(), required=False, label="Table")
    staff_referees = forms.ModelMultipleChoiceField(
        queryset=None, required=False, label="Referees running it"
    )
    staff_users = forms.ModelMultipleChoiceField(
        queryset=None, required=False, label="Other people running it"
    )
    staff = forms.CharField(max_length=200, required=False, label="Staff note")
    reminder_lead_minutes = forms.IntegerField(
        required=False, min_value=0, label="Remind teams (minutes before)"
    )

    def __init__(self, *args, tournament, leagues, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_common(tournament, leagues)
        self.fields["staff_referees"].widget = forms.SelectMultiple()
        self.fields["staff_users"].widget = forms.SelectMultiple()
        self.initial.setdefault(
            "start",
            datetime.datetime.combine(tournament.start_date, datetime.time(9), tzinfo=self.tz),
        )

    def clean(self):
        cleaned = super().clean()
        if (
            "teams" not in self.errors
            and "leagues" not in self.errors
            and not cleaned.get("leagues")
            and not cleaned.get("teams")
        ):
            self.add_error("leagues", "Choose the leagues or teams that get a slot.")
        return cleaned

    def team_list(self) -> list:
        """The chosen teams plus every team of the chosen leagues, in league then name order."""
        ids = {t.pk for t in self.cleaned_data.get("teams") or []}
        league_ids = [lg.pk for lg in self.cleaned_data.get("leagues") or []]
        query = Q(pk__in=ids) | Q(league_id__in=league_ids)
        return list(
            Team.objects.filter(query, league__tournament=self.tournament)
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name", "pk")
        )
