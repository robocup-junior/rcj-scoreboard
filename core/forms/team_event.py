"""Forms for team events (#435). They validate and offer choices; every write is a service
call in ``core.team_events`` (tournament lock, archive re-check, audit)."""

import datetime
import json
import zoneinfo

from django import forms
from django.db.models import Q

from core.event_categories import categories_of, default_scheduling
from core.forms.datetime import TournamentDateTimeField
from core.models import Field, StaffGrant, Team, TournamentMembership, User, Volunteer
from core.numbering import natural_name_key
from core.team_event_models import AVOID, VENUE_KINDS, TeamEvent
from core.widgets import SelectListMultiple


def _team_label(team) -> str:
    return f"{team.league.abbrev} · {team.name}"


class _LeagueChoice(forms.ModelMultipleChoiceField):
    widget = SelectListMultiple

    def label_from_instance(self, obj):
        return f"{obj.abbrev} · {obj.name}"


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
        for name in ("starts_at", "ends_at", "start", "custom_start"):
            if name in self.fields:
                self.fields[name].tournament_timezone = self.tz
                self.fields[name].help_text = f"Local time in {tournament.timezone}."
        table_field = self.fields["tables"] if "tables" in self.fields else self.fields["field"]
        table_field.queryset = Field.objects.filter(tournament=tournament)
        if "tables" in self.fields:
            table_field.label_from_instance = lambda f: f.name
        else:
            table_field.choices = [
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


def _category_choices(tournament, *, venue=True, keep=None):
    """The tournament's event categories (P-C2); ``keep`` stays offered when an edited event
    carries a key that is no longer a category."""
    rows = categories_of(tournament, for_events=True)
    choices = [(c.key, c.label) for c in rows if venue or c.key not in VENUE_KINDS]
    if keep and keep not in {k for k, _ in choices}:
        choices.append((keep, keep.replace("_", " ").capitalize()))
    return choices


class TeamEventForm(_EventFormBase):
    name = forms.CharField(max_length=120)
    kind = forms.ChoiceField(
        label="Event category",
        choices=(),
        initial=TeamEvent.Kind.INTERVIEW,
    )
    scheduling = forms.ChoiceField(
        label="Scheduling",
        choices=[
            ("", "Normal"),
            ("try", "Try to avoid: matches are placed here only with a warning"),
            ("avoid", "Avoid: nothing is placed here"),
            ("info", "Info only: never warns, the scheduler ignores it"),
        ],
        required=False,
        widget=forms.RadioSelect,
        help_text="The event category gives the default when you add the event.",
    )
    starts_at = TournamentDateTimeField()
    ends_at = TournamentDateTimeField()
    place = forms.CharField(
        max_length=120,
        required=False,
        help_text="Free text, e.g. Room B. Leave empty when the event uses a table.",
    )
    tables = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        label="Tables",
        widget=SelectListMultiple,
        help_text="Only when the event holds tables that games use: each is then busy. Events "
        "rarely span tables.",
    )
    # The scope: any combination; nothing selected is the whole competition.
    disciplines = forms.MultipleChoiceField(
        choices=TeamEvent.Discipline.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Every team of the leagues of these disciplines.",
    )
    leagues = _LeagueChoice(
        queryset=None,
        required=False,
        help_text="Every team of these leagues, including teams added later.",
    )
    teams = _TeamChoice(
        queryset=Team.objects.none(),
        required=False,
        label="Teams",
        help_text="One team, or a group of teams, besides the scope above.",
    )
    grid_after = forms.ChoiceField(
        choices=TeamEvent.GridAfter.choices,
        required=False,
        initial=TeamEvent.GridAfter.RESTART,
        label="After an Avoid",
        help_text="Avoid only: where the slot grid continues once it ends.",
    )
    custom_start = TournamentDateTimeField(required=False, label="Grid restarts at")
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
    public = forms.BooleanField(
        required=False,
        label="Also show on the public calendar",
        help_text="And on the tournament home page. The event category gives the default; "
        "who it is told is set by publishing.",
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
        self.fields["kind"].choices = _category_choices(
            tournament, keep=event.kind if event else None
        )
        self.fields["kind"].widget.attrs["data-scheduling-defaults"] = json.dumps(
            {c.key: c.default_scheduling for c in categories_of(tournament)}
        )
        self.fields["leagues"].help_text = (
            "Every team of these leagues, including teams added later. Leagues you cannot "
            "schedule ask for a confirmation when you save."
        )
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
        kind = cleaned.get("kind")
        if (
            not self.can_global
            and "teams" not in self.errors
            and "leagues" not in self.errors
            and not cleaned.get("leagues")
            and not cleaned.get("teams")
            and not cleaned.get("disciplines")
        ):
            self.add_error(
                "leagues",
                "Choose a discipline, a league or teams: only hosts can add an event for the "
                "whole competition.",
            )
        if "public_present" not in self.data:
            cleaned.pop("public", None)  # not asked: the category's default or what it has
        if "scheduling" not in self.data:
            # Not asked (an API call, a test): a new event takes its category's default, an
            # edited one keeps what it has.
            cleaned.pop("scheduling", None)
        scheduling = cleaned.get("scheduling", getattr(self.event, "scheduling", None))
        if scheduling is None:
            scheduling = default_scheduling(self.tournament, kind)
            cleaned["scheduling"] = scheduling
        if scheduling != AVOID:
            cleaned["grid_after"] = ""
        elif not cleaned.get("grid_after"):
            self.add_error("grid_after", "Choose where the grid continues after this block.")
        if cleaned.get("grid_after") != TeamEvent.GridAfter.CUSTOM:
            cleaned["custom_start"] = None
        elif not cleaned.get("custom_start"):
            self.add_error("custom_start", "Enter the time the grid restarts.")
        elif ends and cleaned["custom_start"] < ends:
            self.add_error("custom_start", "The grid cannot restart before the block ends.")
        if kind in VENUE_KINDS:
            cleaned["tables"] = []
        return cleaned

    def service_data(self) -> dict:
        data = {k: v for k, v in self.cleaned_data.items()}
        data["disciplines"] = list(data.get("disciplines") or [])
        data["leagues"] = list(data.get("leagues") or [])
        data["teams"] = list(data.get("teams") or [])
        data["staff_referees"] = list(data.get("staff_referees") or [])
        data["staff_users"] = list(data.get("staff_users") or [])
        data["fields"] = list(data.pop("tables", None) or [])
        data["status"] = data.get("status") or TeamEvent.Status.SCHEDULED
        return data


class SeriesForm(_EventFormBase):
    name = forms.CharField(
        max_length=100,
        help_text="Each slot is named 'name: team', e.g. Interview: Team Alpha.",
    )
    kind = forms.ChoiceField(
        label="Event category",
        choices=(),
        initial=TeamEvent.Kind.INTERVIEW,
    )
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
        self.fields["kind"].choices = _category_choices(tournament, venue=False)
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
