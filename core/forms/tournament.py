import datetime
import re

from django import forms
from django.db import transaction

from core.forms import TIMEZONE_CHOICES
from core.models import (
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    League,
    OrganizerRequest,
    Region,
    Stage,
    StageEntry,
    Team,
    Tournament,
)
from core.scopes import can_create_tournament_in_region
from rescue.models import RescueLeagueConfig
from soccer.models import _SOCCER_TYPE_FIELD as _STAGE_TYPE_CONFIG_FIELD
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    ScheduleTemplate,
    SoccerStageConfig,
    max_rounds_for,
)

_DAY_WINDOW_WIDGETS = {
    "day_starts_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    "day_ends_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
}
_DAY_WINDOW_LABELS = {"day_starts_at": "Day starts at", "day_ends_at": "Day ends at"}


class TournamentCreateForm(forms.ModelForm):
    """``user`` scopes the region picker; ``clean_region`` re-checks a tampered choice."""

    class Meta:
        model = Tournament
        fields = [
            "name",
            "slug",
            "region",
            "start_date",
            "end_date",
            "day_starts_at",
            "day_ends_at",
            "timezone",
            "description",
        ]
        labels = _DAY_WINDOW_LABELS
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            **_DAY_WINDOW_WIDGETS,
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        if user is None or not user.is_authenticated:
            self.fields["region"].queryset = Region.objects.none()
        elif user.is_superuser:
            self.fields["region"].queryset = Region.objects.all().order_by("name")
        else:
            self.fields["region"].queryset = (
                Region.objects.filter(admins__user=user).order_by("name").distinct()
            )

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError("You are not a region admin of the selected region.")
        return region


class OrganizerRequestForm(forms.ModelForm):
    """Any region may be requested; the requester is set by the view."""

    class Meta:
        model = OrganizerRequest
        fields = [
            "region",
            "name",
            "slug",
            "start_date",
            "end_date",
            "timezone",
            "description",
            "message",
        ]
        labels = {"name": "Tournament name", "message": "Message to the region admins"}
        help_texts = {"slug": "Short web address for the tournament, e.g. german-open-2026."}
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
            "message": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].queryset = Region.objects.order_by("name")

    def clean_slug(self):
        # Re-checked on approval; this catches the common clash early.
        slug = self.cleaned_data["slug"]
        if Tournament.objects.filter(slug=slug).exists():
            raise forms.ValidationError("A tournament with this slug already exists.")
        return slug


class TournamentUpdateForm(forms.ModelForm):
    """Edit form. `region` is not editable — transfers are site-admin only."""

    class Meta:
        model = Tournament
        fields = [
            "name",
            "slug",
            "start_date",
            "end_date",
            "day_starts_at",
            "day_ends_at",
            "timezone",
            "has_third_place_match",
            "is_public",
            "show_join_link_to_members",
            "accept_volunteer_requests",
            "description",
        ]
        labels = _DAY_WINDOW_LABELS
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            **_DAY_WINDOW_WIDGETS,
            "description": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "is_public": (
                "Public: anyone can view the schedule, standings and results "
                "without logging in. Private: visible only to you and members "
                "you add."
            ),
        }

    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)


_SOCCER_SCORING_DEFAULTS = {
    "points_win": SOCCER_POINTS_WIN_DEFAULT,
    "points_draw": SOCCER_POINTS_DRAW_DEFAULT,
    "points_loss": SOCCER_POINTS_LOSS_DEFAULT,
    "bye_home_goals": 10,
}


def clean_league_type_scoring(cleaned_data, *, instance=None, add_error=None):
    """League-type/scoring contract shared by ``LeagueForm`` and the admin.

    Soccer needs every scoring field (``add_error`` reports a gap, else defaults fill
    it); Rescue/OnStage clear the points. ``league_type`` is fixed once the league
    exists: it decides which app owns the league's stages, so a change would leave
    stages owned by the wrong app (and Soccer scoring on a non-Soccer league).
    On create, a Rescue league also needs ``rescue_subleague``.
    """
    existing = instance is not None and instance.pk is not None
    if existing:
        submitted = cleaned_data.get("league_type")
        if submitted is not None and submitted != instance.league_type and add_error is not None:
            add_error("league_type", "The league type cannot be changed after creation.")
        cleaned_data["league_type"] = instance.league_type
    league_type = cleaned_data.get("league_type")
    if league_type == League.Type.SOCCER:
        for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
            if cleaned_data.get(field_name) in (None, ""):
                if add_error is not None:
                    add_error(field_name, "This field is required for soccer leagues.")
                else:
                    cleaned_data[field_name] = default
    elif league_type in {League.Type.RESCUE, League.Type.ONSTAGE}:
        cleaned_data["points_win"] = None
        cleaned_data["points_draw"] = None
        cleaned_data["points_loss"] = None
        if cleaned_data.get("bye_home_goals") in (None, ""):
            current = getattr(instance, "bye_home_goals", None)
            cleaned_data["bye_home_goals"] = current or _SOCCER_SCORING_DEFAULTS["bye_home_goals"]

    if existing or league_type != League.Type.RESCUE:
        cleaned_data.pop("rescue_subleague", None)
    elif cleaned_data.get("rescue_subleague") in (None, "") and add_error is not None:
        add_error("rescue_subleague", "Choose which Rescue league this competes in.")
    return cleaned_data


def rescue_subleague_field():
    """Create-only form field; the choice is stored by ``rescue.league_provisioning``."""
    return forms.ChoiceField(
        choices=[("", "---------"), *RescueLeagueConfig.Subleague.choices],
        required=False,
        help_text=(
            "Rescue only: which of the five source leagues this competes in. A Main "
            "competition stage and a Technical Challenge stage are created automatically. "
            "Cannot be changed later."
        ),
    )


class LeagueForm(forms.ModelForm):
    """Create or edit a league; ``tournament`` and ``order`` are set by the view.

    ``abbrev`` is a plain CharField so ``clean_abbrev`` can uppercase before
    validating: the model's regex would reject lowercase first, and
    ``validate_unique`` must see the uppercased value to match the
    ``Upper(abbrev)`` unique index.
    """

    abbrev = forms.CharField(max_length=10)
    league_type = forms.ChoiceField(
        choices=League.Type.choices,
        initial=League.Type.SOCCER,
        help_text=(
            "Choose Soccer, Rescue, or OnStage before setting app-specific options. "
            "Cannot be changed after the league is created."
        ),
    )
    points_win = forms.IntegerField(
        initial=SOCCER_POINTS_WIN_DEFAULT,
        required=False,
        min_value=0,
        help_text="Soccer only: points awarded for a win.",
    )
    points_draw = forms.IntegerField(
        initial=SOCCER_POINTS_DRAW_DEFAULT,
        required=False,
        min_value=0,
        help_text="Soccer only: points awarded for a draw.",
    )
    points_loss = forms.IntegerField(
        initial=SOCCER_POINTS_LOSS_DEFAULT,
        required=False,
        min_value=0,
        help_text="Soccer only: points awarded for a loss.",
    )
    bye_home_goals = forms.IntegerField(
        initial=10,
        required=False,
        min_value=0,
        help_text="Soccer only: goals credited to the team that gets a bye.",
    )
    rescue_subleague = rescue_subleague_field()

    class Meta:
        model = League
        fields = [
            "name",
            "abbrev",
            "league_type",
            "points_win",
            "points_draw",
            "points_loss",
            "bye_home_goals",
            "day_starts_at",
            "day_ends_at",
        ]
        labels = _DAY_WINDOW_LABELS
        widgets = _DAY_WINDOW_WIDGETS

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            # Type and subleague are fixed at creation (see clean_league_type_scoring).
            self.fields["league_type"].disabled = True
            del self.fields["rescue_subleague"]
            if not self.is_bound and self.instance.league_type == League.Type.SOCCER:
                for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
                    if getattr(self.instance, field_name) is None:
                        self.initial.setdefault(field_name, default)
        if tournament is not None:
            # "...leave both blank to use the tournament's (09:00-17:00)."
            field = self.fields["day_starts_at"]
            window = tournament.time_window() or "not set"
            field.help_text = f"{field.help_text.removesuffix('.')} ({window})."

    def clean(self):
        return clean_league_type_scoring(
            super().clean(), instance=self.instance, add_error=self.add_error
        )

    def clean_abbrev(self):
        abbrev = self.cleaned_data["abbrev"].upper()
        if not re.fullmatch(r"[A-Z0-9]+", abbrev):
            raise forms.ValidationError("Use uppercase letters and digits only.")
        return abbrev


_STAGE_TYPE_CHOICES = [
    (STAGE_TYPE_ROUND_ROBIN, "Round-robin"),
    (STAGE_TYPE_SWISS, "Swiss"),
    (STAGE_TYPE_SINGLE_ELIM, "Single elimination"),
]


class StageForm(forms.ModelForm):
    """Stage name + type, plus the type's value on the one-to-one ``SoccerStageConfig``.

    ``league`` / ``order`` / ``league_app`` are set by the view and ``status`` by
    the fixture pipeline. Only the config field matching ``stage_type`` is
    required; ``save()`` writes it and nulls the other two.
    """

    stage_type = forms.ChoiceField(
        choices=_STAGE_TYPE_CHOICES,
        widget=forms.Select(attrs={"data-stage-type-select": ""}),
    )
    rr_legs = forms.TypedChoiceField(
        choices=SoccerStageConfig.RRLegs.choices,
        coerce=int,
        required=False,
        label="Round-robin legs",
        help_text="How many times each pair plays: single (1) or double (2).",
    )
    swiss_rounds = forms.IntegerField(
        min_value=1,
        # PositiveIntegerField's max: an oversized value is a form error, not a DB overflow.
        max_value=2_147_483_647,
        required=False,
        label="Swiss rounds",
        help_text="Total number of Swiss rounds to run.",
    )
    se_bracket_size = forms.TypedChoiceField(
        choices=[(n, str(n)) for n in SUPPORTED_SE_BRACKET_SIZES],
        coerce=int,
        required=False,
        label="Bracket size",
        help_text="Number of bracket slots (a power of 2). Byes fill any gap.",
    )

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            # Drop the other types' values (stale JS-hidden inputs) before field
            # validation, or an invalid one would block a submit on a hidden field.
            keep = _STAGE_TYPE_CONFIG_FIELD.get(self.data.get(self.add_prefix("stage_type")))
            self.data = self.data.copy()
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if name != keep:
                    self.data.pop(self.add_prefix(name), None)
        config = getattr(self.instance, "soccer_config", None)
        if config is not None:
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if getattr(config, name) is not None:
                    self.initial.setdefault(name, getattr(config, name))

    def clean(self):
        cleaned = super().clean()
        field = _STAGE_TYPE_CONFIG_FIELD.get(cleaned.get("stage_type"))
        # A field that failed its own validation is absent from cleaned_data;
        # don't stack a misleading "required" error on top.
        if not field or field in self.errors:
            return cleaned
        if cleaned.get(field) in (None, ""):
            self.add_error(field, "This field is required for this stage type.")
        elif field == "swiss_rounds":
            self._check_swiss_rounds_feasible(cleaned[field])
        return cleaned

    def _check_swiss_rounds_feasible(self, swiss_rounds):
        # Only checkable once the stage has >= 2 active entries; before that the
        # fixture generator is the gate, as in SoccerStageConfig.clean().
        if self.instance.pk is None:
            return
        n = self.instance.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n >= 2 and swiss_rounds > max_rounds_for(n):
            self.add_error(
                "swiss_rounds",
                forms.ValidationError(
                    "A Swiss stage with %(n)s teams admits at most %(r_max)s "
                    "rounds before rematches become forced.",
                    params={"n": n, "r_max": max_rounds_for(n)},
                ),
            )

    def save(self, commit=True):
        with transaction.atomic():
            stage = super().save(commit=commit)
            if commit:
                self._save_config(stage)
        return stage

    def _save_config(self, stage):
        # update_or_create rather than the cached reverse relation: a concurrent
        # request may have created the row since __init__ read it. Seeding
        # fields stay out of ``defaults`` so a type edit keeps them.
        defaults = dict.fromkeys(_STAGE_TYPE_CONFIG_FIELD.values())
        field_name = _STAGE_TYPE_CONFIG_FIELD[stage.stage_type]
        defaults[field_name] = self.cleaned_data[field_name]
        SoccerStageConfig.objects.update_or_create(stage=stage, defaults=defaults)


class StageEntryForm(forms.ModelForm):
    """One StageEntry on the required ``stage``; ``team`` is fixed once the entry exists."""

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]

    def __init__(self, *args, stage=None, **kwargs):
        super().__init__(*args, **kwargs)
        if stage is None:
            raise TypeError("StageEntryForm requires stage=")
        self._stage = stage
        self.instance.stage = stage

        qs = Team.objects.filter(league=stage.league)
        if self.instance.pk is None:
            qs = qs.exclude(stage_entries__stage=stage)
        self.fields["team"].queryset = qs.order_by("name")

        # Dropped (not disabled) so a tampered POST cannot swap the team.
        if self.instance.pk is not None:
            self.fields.pop("team", None)

    def validate_unique(self):
        # ``stage`` is not a form field, so Django would skip the (stage, team)
        # checks; put it back in scope so duplicates are form errors.
        exclude = self._get_validation_exclusions()
        exclude.discard("stage")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)
        try:
            self.instance.validate_constraints(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)


class ScheduleTemplateForm(forms.ModelForm):
    """Edits the tournament's existing template (created by signal) in whole minutes."""

    default_match_duration_minutes = forms.IntegerField(
        min_value=1,
        label="Default match duration (minutes)",
        help_text=(
            "Applied to matches with no explicit duration of their own. "
            "Also drives referee availability checks and auto-placement."
        ),
    )
    default_period_duration_minutes = forms.IntegerField(
        min_value=1,
        label="Period duration (minutes)",
        help_text=(
            "Length of one referee-app play period; a match runs two of "
            "these plus a half-time break in between."
        ),
    )
    default_half_time_duration_minutes = forms.IntegerField(
        min_value=0,
        label="Half-time duration (minutes)",
        help_text="Referee-app break between the two periods.",
    )
    break_between_matches_minutes = forms.IntegerField(
        min_value=0,
        label="Break between matches (minutes)",
        help_text="Gap the auto-placer leaves between matches on a field.",
    )

    DURATION_FIELDS = {
        "default_match_duration": "default_match_duration_minutes",
        "default_period_duration": "default_period_duration_minutes",
        "default_half_time_duration": "default_half_time_duration_minutes",
        "break_between_matches": "break_between_matches_minutes",
    }

    field_order = [
        "default_match_duration_minutes",
        "default_period_duration_minutes",
        "default_half_time_duration_minutes",
        "break_between_matches_minutes",
        "autoplace_enabled",
    ]

    class Meta:
        model = ScheduleTemplate
        fields = ["autoplace_enabled"]
        help_texts = {
            "autoplace_enabled": (
                "When on, auto-placement may schedule this tournament's "
                "matches. Turn off to place every match manually."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for attr, name in self.DURATION_FIELDS.items():
            self.fields[name].initial = self._stored_minutes(attr)

    def _stored_minutes(self, attr):
        return round(getattr(self.instance, attr).total_seconds() / 60)

    def _duration(self, attr):
        """The stored value while its minute input is untouched, so sub-minute values survive."""
        minutes = self.cleaned_data[self.DURATION_FIELDS[attr]]
        if minutes == self._stored_minutes(attr):
            return getattr(self.instance, attr)
        return datetime.timedelta(minutes=minutes)

    def clean(self):
        # The DB enforces slot >= 2 * period + half_time and a model ``clean`` does not
        # run for these non-model fields, so mirror it for a friendly error.
        cleaned = super().clean()
        if all(cleaned.get(name) is not None for name in self.DURATION_FIELDS.values()):
            slot = self._duration("default_match_duration")
            period = self._duration("default_period_duration")
            half_time = self._duration("default_half_time_duration")
            live_clock = 2 * period + half_time
            if slot < live_clock:
                raise forms.ValidationError(
                    f"Match slot ({slot.total_seconds() / 60:g} min) must fit the live play "
                    f"clock: 2 periods + half-time = {live_clock.total_seconds() / 60:g} min."
                )
        return cleaned

    def save(self, commit=True):
        for attr in self.DURATION_FIELDS:
            setattr(self.instance, attr, self._duration(attr))
        return super().save(commit=commit)
