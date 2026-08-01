"""Forms for core HTML views."""

import datetime
import re
import zoneinfo

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone as dj_timezone
from django_countries import countries

from core.models import (
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    League,
    MailTemplate,
    Region,
    Stage,
    StageEntry,
    Team,
    Tournament,
    Venue,
)
from core.richtext import sanitize_host_html
from core.scopes import can_create_tournament_in_region

# Which SoccerStageConfig field each soccer stage type drives. Reused from
# soccer.models rather than re-declared so the form's required-field and
# upsert logic can't drift from the model's set of stage types — the form
# already depends on several soccer internals (SoccerStageConfig,
# SUPPORTED_SE_BRACKET_SIZES, max_rounds_for), so importing this mapping
# crosses no new boundary. (The template's show/hide toggle still lists the
# stage-type slugs literally; a fourth type would also need a wrapper there.)
from soccer.models import _SOCCER_TYPE_FIELD as _STAGE_TYPE_CONFIG_FIELD

# The stage-type choices live in the soccer app because stage types
# are app-specific. Importing them here is the only place core depends
# on soccer; keep it bounded to this module. If a second league app
# ever ships, replace this import with a registry.
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    SoccerStageConfig,
    VenueAvailability,
    max_rounds_for,
)

# Timezone choices computed once at module import; same set for the
# lifetime of the process (several hundred entries, ~10KB).
_TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())


class TournamentCreateForm(forms.ModelForm):
    """Create-time form. `user` kwarg scopes the region picker.

    On submit, clean_region re-verifies the region against the scope
    helper so a tampered <select> value cannot slip past.
    """

    class Meta:
        model = Tournament
        fields = ["name", "slug", "region", "start_date", "end_date", "timezone", "description"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = forms.ChoiceField(choices=_TIMEZONE_CHOICES)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        if user is None or not user.is_authenticated:
            # No useful region choices for anonymous callers; the view
            # should reject these before this branch is reached.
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


class TournamentUpdateForm(forms.ModelForm):
    """Edit form. `region` is not editable — transfers are site-admin only."""

    class Meta:
        model = Tournament
        fields = [
            "name",
            "slug",
            "start_date",
            "end_date",
            "timezone",
            "has_third_place_match",
            "is_public",
            "description",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "is_public": (
                "Public: anyone can view the schedule, standings and results "
                "without logging in. Private: visible only to you and members "
                "you add."
            ),
        }

    timezone = forms.ChoiceField(choices=_TIMEZONE_CHOICES)


_SOCCER_SCORING_FIELDS = ("points_win", "points_draw", "points_loss", "bye_home_goals")
_SOCCER_SCORING_DEFAULTS = {
    "points_win": SOCCER_POINTS_WIN_DEFAULT,
    "points_draw": SOCCER_POINTS_DRAW_DEFAULT,
    "points_loss": SOCCER_POINTS_LOSS_DEFAULT,
    "bye_home_goals": 10,
}


def clean_league_type_scoring(cleaned_data, *, instance=None, add_error=None):
    """Apply the league-type/scoring contract shared by UI and admin forms."""
    league_type = cleaned_data.get("league_type")
    if league_type == League.Type.SOCCER:
        for field_name in _SOCCER_SCORING_FIELDS:
            value = cleaned_data.get(field_name)
            if value in (None, ""):
                if add_error is not None:
                    add_error(field_name, "This field is required for soccer leagues.")
                else:
                    cleaned_data[field_name] = _SOCCER_SCORING_DEFAULTS[field_name]
    elif league_type in {League.Type.RESCUE, League.Type.ONSTAGE}:
        cleaned_data["points_win"] = None
        cleaned_data["points_draw"] = None
        cleaned_data["points_loss"] = None
        if cleaned_data.get("bye_home_goals") in (None, ""):
            current = getattr(instance, "bye_home_goals", None)
            cleaned_data["bye_home_goals"] = current or _SOCCER_SCORING_DEFAULTS["bye_home_goals"]

    if league_type == League.Type.RESCUE and cleaned_data.get("rescue_subleague") in (None, ""):
        if add_error is not None:
            add_error("rescue_subleague", "Choose which Rescue league this competes in.")
    elif league_type != League.Type.RESCUE:
        cleaned_data["rescue_subleague"] = ""
    return cleaned_data


class LeagueForm(forms.ModelForm):
    """Create or edit a league (same shape for both).

    ``tournament`` and ``order`` are set by the view, not the form:
    hidden fields would be tamperable via devtools; view-level
    assignment is the authoritative boundary.

    League type is selected before app-specific configuration. Soccer leagues
    require win/draw/loss points and bye-goal config; Rescue and OnStage ignore
    those fields and keep them blank at the data boundary.
    """

    abbrev = forms.CharField(max_length=10)
    league_type = forms.ChoiceField(
        choices=League.Type.choices,
        initial=League.Type.SOCCER,
        help_text="Choose Soccer, Rescue, or OnStage before setting app-specific options.",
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
    rescue_subleague = forms.ChoiceField(
        choices=[("", "---------"), *League.RescueSubleague.choices],
        required=False,
        help_text=(
            "Rescue only: which of the five source leagues this competes "
            "in. A Main competition stage and a Technical Challenge stage "
            "are created automatically."
        ),
    )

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
            "rescue_subleague",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if (
            not self.is_bound
            and self.instance.pk
            and self.instance.league_type == League.Type.SOCCER
        ):
            for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
                if getattr(self.instance, field_name) is None:
                    self.initial.setdefault(field_name, default)

    def clean(self):
        cleaned = super().clean()
        return clean_league_type_scoring(
            cleaned,
            instance=self.instance,
            add_error=self.add_error,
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
    """Create or edit a stage (same shape for both).

    ``league`` and ``order`` are set by the view (league from the URL,
    order as max+1). ``league_app`` is hardcoded to ``"soccer"`` in
    the view; soccer is the only supported league app today.
    ``status`` stays at the model default and is not host-editable —
    transitions are driven by fixture generation and match entry.

    The three type-specific fields (``rr_legs`` / ``swiss_rounds`` /
    ``se_bracket_size``) are *not* ``Stage`` columns — they live on the
    one-to-one ``SoccerStageConfig``. They are declared here so a host
    can set the value fixture generation requires straight from the
    stage form instead of dropping into the Django admin (without this,
    the fixture-generation precondition tells the host to "edit the
    stage" to set a value that the edit form never exposed). Each is
    ``required=False`` at the field level; ``clean()`` enforces the one
    that matches the chosen ``stage_type`` and ignores the other two.
    ``apply_config()`` then upserts the config row.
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
        # Cap at the PositiveIntegerField range so an oversized value is a
        # form error, not a DB overflow (DataError 500) at save time —
        # rr_legs/se_bracket_size are bounded by their choices, this is the
        # only free-form numeric config field.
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
            self._drop_unselected_config_fields()
        # On edit, pre-fill the field matching the existing config so the
        # host sees the current value instead of a blank control. Setting
        # self.initial is what BoundField.value() reads (it wins over
        # field.initial), so that single assignment is load-bearing.
        config = getattr(self.instance, "soccer_config", None)
        if config is not None:
            for field_name in _STAGE_TYPE_CONFIG_FIELD.values():
                value = getattr(config, field_name)
                if value is not None:
                    self.initial.setdefault(field_name, value)

    def _drop_unselected_config_fields(self):
        """Blank the config fields that don't match the submitted
        ``stage_type`` before per-field validation runs.

        Django cleans each field (running ``IntegerField``/
        ``TypedChoiceField`` validators) before ``clean()`` gets a chance
        to ignore the non-matching ones. A stale, individually-invalid
        value left behind in a JS-hidden input — e.g. ``swiss_rounds=0``
        after the host switched the stage to round-robin — would otherwise
        raise an error on a field the host can no longer see, leaving the
        form mysteriously un-submittable. Clearing the irrelevant keys
        from the bound data sidesteps that; the JS also disables hidden
        inputs, so this is the no-JS safety net.
        """
        submitted_type = self.data.get(self.add_prefix("stage_type"))
        keep = _STAGE_TYPE_CONFIG_FIELD.get(submitted_type)
        irrelevant = [
            self.add_prefix(name) for name in _STAGE_TYPE_CONFIG_FIELD.values() if name != keep
        ]
        self.data = self.data.copy()
        for key in irrelevant:
            self.data.pop(key, None)

    def clean(self):
        cleaned = super().clean()
        stage_type = cleaned.get("stage_type")
        required_field = _STAGE_TYPE_CONFIG_FIELD.get(stage_type)
        # Skip when the matching field already has a field-level error
        # (e.g. an out-of-range value): Django drops invalid values from
        # cleaned_data, so a naive "missing?" check would stack a
        # misleading "required" message on top of the real one.
        if required_field and required_field not in self.errors:
            if cleaned.get(required_field) in (None, ""):
                self.add_error(
                    required_field,
                    forms.ValidationError("This field is required for this stage type."),
                )
            elif stage_type == STAGE_TYPE_SWISS:
                self._validate_swiss_rounds_feasible(cleaned.get("swiss_rounds"))
        return cleaned

    def _validate_swiss_rounds_feasible(self, swiss_rounds):
        """Reject a Swiss round count above ``max_rounds_for(N)`` when the
        stage already has N >= 2 active entries.

        At create time (no pk, or fewer than two active entries) N is not
        yet meaningful, so the count is left to the fixture generator —
        matching ``SoccerStageConfig.clean()``. But once entries exist,
        validate here so the host gets a form error instead of the
        next-round UI accepting an infeasible maximum that only fails when
        rematch-free pairings are exhausted at generation time.
        """
        if not swiss_rounds or self.instance.pk is None:
            return
        n = self.instance.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n < 2:
            return
        r_max = max_rounds_for(n)
        if swiss_rounds > r_max:
            self.add_error(
                "swiss_rounds",
                forms.ValidationError(
                    "A Swiss stage with %(n)s teams admits at most %(r_max)s "
                    "rounds before rematches become forced.",
                    params={"n": n, "r_max": r_max},
                ),
            )

    def apply_config(self, stage):
        """Create or update the stage's ``SoccerStageConfig`` from the
        cleaned, type-matched value. Must be called after ``save()`` (the
        stage needs a pk) and inside the view's transaction.

        Sets the field matching ``stage.stage_type`` and nulls the other
        two so the 'exactly one type field set' DB constraint holds even
        when the host changes the stage type on edit. Seeding fields
        (``seed_source_stage`` / ``num_qualifiers`` / ``auto_seeded_at``)
        are kept out of ``defaults`` so an existing row's seeding survives
        a config-shape edit untouched.

        Uses ``update_or_create`` rather than a read-then-save: the form's
        ``__init__`` may have cached a missing relation as ``None``, and a
        concurrent request could have created the row since. A manual
        ``filter().first() or save()`` is a check-then-insert race — on the
        edit path the view holds no row lock, so two simultaneous POSTs for
        a config-less legacy stage could both INSERT and trip the OneToOne
        unique constraint (a host-facing 500). ``update_or_create`` runs
        ``select_for_update`` + ``get_or_create`` inside the view's
        transaction, so the losing INSERT re-fetches and updates instead.

        Swiss feasibility (rounds vs. entry count) is not re-checked
        here: ``clean()`` already rejects an over-max round count once the
        stage has entries, and for a freshly created stage with no entries
        the fixture-generation precondition remains the authoritative gate
        — matching ``SoccerStageConfig.clean()``.
        """
        field_name = _STAGE_TYPE_CONFIG_FIELD[stage.stage_type]
        config, _ = SoccerStageConfig.objects.update_or_create(
            stage=stage,
            defaults={
                "rr_legs": None,
                "swiss_rounds": None,
                "se_bracket_size": None,
                field_name: self.cleaned_data[field_name],
            },
        )
        return config


class TeamForm(forms.ModelForm):
    """Create or edit a team (same shape for both).

    ``league`` is passed by the view as a constructor kwarg, not as
    a form field: a hidden field would be tamperable via devtools,
    and view-level assignment is the authoritative boundary. Pinning
    league on ``self.instance`` at ``__init__`` time — before any
    validation runs — lets Django's stock ``validate_unique`` include
    ``(league, name)`` and ``(league, start_number)`` in its checks,
    so collisions surface as field-level form errors instead of
    IntegrityError at save-time.

    Views must pass ``league=...``. UpdateView also passes it even
    though ``instance`` already carries a league — re-assigning the
    same FK is a no-op and keeps the view layer uniform.
    """

    class Meta:
        model = Team
        fields = [
            "name",
            "country",
            "start_number",
            "seed",
            "mentor_name",
            "mentor_email",
            "members",
        ]
        widgets = {
            "members": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        if league is not None:
            self.instance.league = league

    def validate_unique(self):
        # ``league`` is pinned on ``self.instance`` by ``__init__``,
        # but Django's default exclusion logic
        # (``BaseModelForm._get_validation_exclusions``) excludes any
        # field not present in ``self.fields`` — which would drop
        # ``league`` from the exclusion-aware unique checks and
        # disable the ``(league, name)`` /
        # ``(league, start_number)`` uniqueness constraints at form
        # time. Re-run validation with ``league`` back in scope so
        # those constraints surface as form errors instead of
        # IntegrityError at save-time.
        exclude = self._get_validation_exclusions()
        exclude.discard("league")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)
        try:
            self.instance.validate_constraints(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)


class TeamImportUploadForm(forms.Form):
    """CSV upload for bulk team import.

    Plain Form (not ModelForm) — the preview/confirm flow writes Team
    rows itself; this form only validates the upload. The row-count
    cap is enforced in core.csv_import.parse_teams_csv, not here, since
    the form has no parse step.
    """

    csv_file = forms.FileField(
        label="CSV file",
        help_text="UTF-8 CSV with a header row. Max 1 MB, 500 rows.",
    )

    def clean_csv_file(self):
        f = self.cleaned_data["csv_file"]
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.",
                params={"size": f.size},
            )
        return f


class VenueForm(forms.ModelForm):
    """Create or edit a venue.

    ``leagues`` is not a form field; the view pins it on create and
    leaves it untouched on edit. ``tournament`` is pinned from
    ``league.tournament`` at ``__init__`` so ``validate_unique`` can
    check the ``(tournament, name)`` constraint and surface collisions
    as form errors rather than IntegrityError at save-time.
    """

    class Meta:
        model = Venue
        fields = ["name", "short_name"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Only pin the tournament on create. On edit the venue already
        # carries its tournament FK; rewriting it would silently hijack
        # a cross-tournament venue into the wrong tournament.
        if league is not None and self.instance.pk is None:
            self.instance.tournament = league.tournament

    def validate_unique(self):
        # The ``(tournament, name)`` UniqueConstraint is a multi-field
        # constraint that Django routes to NON_FIELD_ERRORS (``__all__``)
        # rather than to a named field. Surface it as a non-field error
        # via the standard ``validate_constraints`` path. Mirrors
        # ``TeamForm.validate_unique``: discard the FK-pinned exclusion
        # so the constraint is checked, then let Django's machinery
        # route the error.
        exclude = self._get_validation_exclusions()
        exclude.discard("tournament")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)
        try:
            self.instance.validate_constraints(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)


class VenueAvailabilityForm(forms.ModelForm):
    """Create or edit one availability window.

    Emits a non-blocking warning (not a ``ValidationError``) when
    ``date`` falls outside the tournament's
    ``start_date..end_date``. The view iterates ``form.warnings``
    after a successful save and pushes each message into Django's
    messages framework at WARNING level; save still succeeds.
    """

    class Meta:
        model = VenueAvailability
        fields = ["date", "starts_at", "ends_at"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, venue, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings: list[str] = []
        self.instance.venue = venue
        self._tournament = venue.tournament

    def clean(self):
        cleaned = super().clean()
        self.warnings = []  # Re-validation must start fresh.
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            raise forms.ValidationError({"ends_at": "End time must be after start time."})
        date = cleaned.get("date")
        if date:
            t = self._tournament
            if date < t.start_date or date > t.end_date:
                self.warnings.append(
                    f"Date {date.isoformat()} is outside the "
                    f"tournament window "
                    f"({t.start_date.isoformat()} - "
                    f"{t.end_date.isoformat()}). The window will "
                    "still be saved."
                )
        return cleaned


class StageEntryForm(forms.ModelForm):
    """Create or edit a single StageEntry.

    The ``stage`` FK is pinned by the view via the required ``stage=``
    kwarg so ``(stage, team)`` unique validation runs with stage in
    scope. The team picker is narrowed to the stage's league and, on
    create, excludes teams already entered into the stage so the
    dropdown is the authoritative filter; the unique constraint remains
    the DB-level safety net.

    On update, ``team`` is dropped from the editable fields — team
    identity is immutable for a given entry; the caller deletes +
    re-creates if they need to swap teams.
    """

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]

    def __init__(self, *args, stage=None, **kwargs):
        super().__init__(*args, **kwargs)
        if stage is None:
            # Programmer error — the view is wired wrong. TypeError,
            # not ValidationError, mirrors ``VenueAvailabilityForm``'s
            # required-kwarg contract.
            raise TypeError("StageEntryForm requires stage=")
        self._stage = stage
        self.instance.stage = stage

        qs = Team.objects.filter(league=stage.league)
        if self.instance.pk is None:
            qs = qs.exclude(stage_entries__stage=stage)
        self.fields["team"].queryset = qs.order_by("name")

        # Update mode: team identity is immutable. Drop the field so a
        # tampered POST cannot swap the team on an existing entry.
        if self.instance.pk is not None:
            self.fields.pop("team", None)

    def validate_unique(self):
        # Same rationale as ``TeamForm.validate_unique``: ``stage`` is
        # pinned on ``self.instance`` but Django excludes fields not
        # in ``self.fields`` from the exclusion-aware unique checks,
        # which would drop ``(stage, team)`` uniqueness at form time.
        # Re-run validation with ``stage`` back in scope so collisions
        # surface as form errors instead of IntegrityError at save.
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


class CatigoalImportForm(forms.Form):
    """Region-level form to import a CatiGoal tournament. The region picker
    is scoped to the regions the user administers (mirrors
    TournamentCreateForm); clean_region re-verifies the choice."""

    slug = forms.CharField(
        label="CatiGoal tournament code",
        help_text="The code in the CatiGoal URL, e.g. RCJI25.",
    )
    region = forms.ModelChoiceField(queryset=Region.objects.none())
    default_country = forms.ChoiceField(
        required=False,
        choices=[("", "— none (leave blank, flag for manual fix) —"), *countries],
        help_text="Applied to teams whose country can't be parsed from CatiGoal.",
    )
    timezone = forms.ChoiceField(
        required=False,
        choices=[("", "— use CatiGoal's published timezone —"), *_TIMEZONE_CHOICES],
        help_text="Override the tournament timezone (required if CatiGoal omits it).",
    )
    points_win = forms.IntegerField(initial=3, min_value=0)
    points_draw = forms.IntegerField(initial=1, min_value=0)
    points_loss = forms.IntegerField(initial=0, min_value=0)
    is_public = forms.BooleanField(
        required=False,
        initial=False,
        label="Make tournament public",
        help_text="Public: anyone can view this tournament's schedule, standings "
        "and results without logging in. Private (default): visible only to you "
        "and people you add as members. You can change this later in tournament "
        "settings.",
    )
    import_scores = forms.BooleanField(
        required=False,
        initial=False,
        label="Import scores from CatiGoal",
        help_text="Bring in already-played results as completed matches (points "
        "recomputed from the scheme above). Off = import as empty fixtures to "
        "score here.",
    )
    replace_imported = forms.BooleanField(
        required=False,
        initial=False,
        label="Allow merging into a tournament that has non-CatiGoal matches",
    )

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


class RefereeForm(forms.ModelForm):
    """Create or edit a referee plus its league eligibility.

    ``tournament`` is passed by the view as a constructor kwarg, not as
    a form field: a hidden field would be tamperable via devtools, and
    view-level assignment is the authoritative boundary. The tournament
    is pinned on ``self.instance`` at ``__init__`` (create only — on
    edit the instance already carries its tournament FK).

    The ``leagues`` field is a UI proxy for ``RefereeLeagueEligibility``
    rows: its queryset is scoped to the tournament's leagues, and on
    edit its initial value reflects the referee's existing
    eligibilities. The form does NOT write eligibility rows in
    ``save()`` (a ``ModelForm`` only knows about the Referee row);
    instead the view calls :meth:`sync_eligibility` inside its
    transaction after saving the referee.
    """

    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text="Leagues this referee may officiate.",
    )

    email = forms.EmailField(
        required=False,
        label="Login email",
        help_text=(
            "Optional. Links this referee to a login account so they can "
            "see their own schedule. Leave blank to keep them unlinked."
        ),
    )

    class Meta:
        model = Referee
        fields = ["first_name", "last_name", "active", "position", "notes"]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        if tournament is None:
            # Programmer error — the view is wired wrong. TypeError,
            # not ValidationError, mirrors the required-kwarg contract
            # used by the availability / stage-entry forms.
            raise TypeError("RefereeForm requires tournament=")
        self._tournament = tournament
        self._linked_user = None
        # Only pin the tournament on create. On edit the referee already
        # carries its tournament FK; rewriting it would silently hijack
        # a referee into the wrong tournament.
        if self.instance.pk is None:
            self.instance.tournament = tournament
        self.fields["leagues"].queryset = tournament.leagues.order_by("order", "abbrev")
        if self.instance.pk is not None:
            self.fields["leagues"].initial = list(
                self.instance.league_eligibilities.values_list("league_id", flat=True)
            )
        if self.instance.pk is not None and self.instance.user_id is not None:
            self.fields["email"].initial = self.instance.user.email

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        self._linked_user = None
        if email:
            User = get_user_model()
            existing = User.objects.filter(email__iexact=email).first()
            if existing is not None:
                clash = (
                    Referee.objects.filter(tournament=self._tournament, user=existing)
                    .exclude(pk=self.instance.pk or 0)
                    .exists()
                )
                if clash:
                    raise forms.ValidationError(
                        "That account is already linked to another referee in this tournament."
                    )
                self._linked_user = existing
        return email

    def clean(self):
        cleaned = super().clean()
        # Refuse to drop a league's eligibility while the referee is still
        # assigned to matches in that league: MatchReferee.clean() only
        # checks eligibility at assignment time, so removing it here would
        # silently leave an ineligible referee on already-scheduled matches.
        if self.instance.pk is not None and "leagues" in cleaned:
            selected = {league.pk for league in cleaned["leagues"]}
            existing = set(self.instance.league_eligibilities.values_list("league_id", flat=True))
            removed = existing - selected
            if removed:
                blocked = (
                    self.instance.match_assignments.filter(match__stage__league_id__in=removed)
                    .values_list("match__stage__league__abbrev", flat=True)
                    .distinct()
                )
                blocked = sorted(set(blocked))
                if blocked:
                    self.add_error(
                        "leagues",
                        forms.ValidationError(
                            "Cannot remove eligibility for %(leagues)s: this "
                            "referee is still assigned to matches there. "
                            "Reassign those matches first.",
                            params={"leagues": ", ".join(blocked)},
                        ),
                    )
        # Symmetrically, refuse to deactivate a referee who still has match
        # assignments: MatchReferee.clean() rejects inactive referees only at
        # assignment time, so flipping active=False here would strand them on
        # already-scheduled matches. self.instance.active is still the stored
        # value at clean() time (ModelForm assigns cleaned data in _post_clean).
        if (
            self.instance.pk is not None
            and self.instance.active
            and cleaned.get("active") is False
            and self.instance.match_assignments.exists()
        ):
            self.add_error(
                "active",
                forms.ValidationError(
                    "Cannot deactivate: this referee is still assigned to "
                    "matches. Reassign those matches first."
                ),
            )
        return cleaned

    def save(self, commit=True):
        email = self.cleaned_data.get("email", "")
        if not email:
            self.instance.user = None
        else:
            User = get_user_model()
            user = self._linked_user or User.objects.filter(email__iexact=email).first()
            if user is None:
                user = User.objects.create_user(email=email)
            self.instance.user = user
        return super().save(commit=commit)

    def sync_eligibility(self, referee):
        """Diff selected leagues against existing eligibility rows.

        Creates rows for newly-selected leagues and deletes rows for
        deselected ones. Idempotent: re-running with the same selection
        is a no-op. Errors are NOT swallowed — a failed create/delete
        propagates so the view's transaction rolls back.
        """
        selected = {league.pk for league in self.cleaned_data["leagues"]}
        existing = {elig.league_id: elig for elig in referee.league_eligibilities.all()}
        existing_ids = set(existing)
        for league_id in selected - existing_ids:
            # get_or_create (not create) so a concurrent request that already
            # inserted the same (referee, league) pair is a no-op here rather
            # than a unique-constraint IntegrityError (host-facing 500).
            RefereeLeagueEligibility.objects.get_or_create(referee=referee, league_id=league_id)
        for league_id in existing_ids - selected:
            existing[league_id].delete()


class RefereeAvailabilityForm(forms.ModelForm):
    """Create or edit one referee availability window.

    The model stores aware ``starts_at`` / ``ends_at`` DateTimeFields,
    but the UI presents a ``date`` + ``starts_at`` (time) + ``ends_at``
    (time) trio for *UI* parity with ``VenueAvailabilityForm`` — the
    field/model binding differs (venue stores date + naive times; this
    form combines the trio into the model's aware DateTimeFields in the
    TOURNAMENT'S timezone via zoneinfo + ``make_aware`` at clean time).

    Unlike ``VenueAvailabilityForm`` (whose model permits out-of-range
    windows and only warns), ``RefereeAvailability.clean()`` *rejects* a
    window that falls entirely outside the tournament's date range. We
    therefore leave that check to the model — combining the date/time
    fields onto ``self.instance`` lets ``ModelForm._post_clean`` run the
    model's ``clean()`` and surface its range error as a form error,
    rather than a save-time crash. No warning path: out-of-range here is
    a hard error, not a "save anyway".

    ``end_date`` is optional and defaults to ``date`` so the common
    same-day window stays a three-field form. It exists because the model
    stores two independent datetimes and admits multi-day / overnight
    windows: without an end date, editing such a window (e.g. one created
    in the admin) would derive ``ends_at`` from the *start* date and
    silently truncate the window. The end/start comparison is therefore
    on the combined datetimes, not the bare times, so an overnight
    window (``end_date`` = next day, earlier clock time) is valid.
    """

    date = forms.DateField(label="Start date", widget=forms.DateInput(attrs={"type": "date"}))
    starts_at = forms.TimeField(label="Start time", widget=forms.TimeInput(attrs={"type": "time"}))
    end_date = forms.DateField(
        label="End date",
        required=False,
        help_text="Leave blank for a same-day window.",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    ends_at = forms.TimeField(label="End time", widget=forms.TimeInput(attrs={"type": "time"}))

    class Meta:
        model = RefereeAvailability
        # The date/time inputs are not model fields; the datetime fields
        # are written in ``clean()``. Declaring no model fields keeps the
        # ModelForm from binding the raw aware DateTimeFields to widgets.
        fields: list[str] = []

    def __init__(self, *args, referee, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.referee = referee
        self._tournament = referee.tournament
        self._tz = zoneinfo.ZoneInfo(self._tournament.timezone)
        # On edit, decompose the stored aware instants back into the
        # date/time fields, converted to the tournament timezone. end_date
        # is always populated so a multi-day window round-trips intact.
        if self.instance.pk is not None:
            local_start = self.instance.starts_at.astimezone(self._tz)
            local_end = self.instance.ends_at.astimezone(self._tz)
            self.initial.setdefault("date", local_start.date())
            self.initial.setdefault("starts_at", local_start.time())
            self.initial.setdefault("end_date", local_end.date())
            self.initial.setdefault("ends_at", local_end.time())

    def clean(self):
        cleaned = super().clean()
        date = cleaned.get("date")
        end_date = cleaned.get("end_date") or date  # same-day when blank
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if date and starts_at and ends_at:
            # Combine onto the instance so the model's clean() (range
            # check) runs in _post_clean and surfaces as a form error.
            start_dt = dj_timezone.make_aware(datetime.datetime.combine(date, starts_at), self._tz)
            end_dt = dj_timezone.make_aware(datetime.datetime.combine(end_date, ends_at), self._tz)
            # Compare the combined datetimes (not the bare times) so an
            # overnight window with an earlier end clock time is accepted.
            if end_dt <= start_dt:
                raise forms.ValidationError({"ends_at": "End must be after start."})
            self.instance.starts_at = start_dt
            self.instance.ends_at = end_dt
        return cleaned


# ---------------------------------------------------------------------------
# Mail (core.mail_views): compose form (dynamic team queryset, not a
# ModelForm -- the recipient list is teams, not a field on OutboundEmail
# itself) + a plain ModelForm for the tournament-scoped template CRUD.
# ---------------------------------------------------------------------------


class MailComposeForm(forms.Form):
    """Team picker + subject/body + optional schedule time. ``teams`` is a
    plain multi-select fallback (Teams' filter-chip UI, per
    templates/team/list_all.html, has not landed yet -- no chip markup to
    reuse) scoped to the current tournament's teams in ``__init__``.
    """

    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        label="Recipients",
        help_text="Teams with no mentor email on file are skipped automatically.",
    )
    subject = forms.CharField(max_length=255)
    html_body = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "rows": 10,
                "data-rich-text": "true",
                "data-placeholder": "Write the email…",
            }
        ),
        label="HTML body",
        help_text="Use ${team_name}, ${team_id}, ${tournament_name}, ${league_name}, "
        "${portal_url} — substituted per recipient. Formatted with the toolbar above "
        "the box; sanitized to a safe HTML subset on save.",
    )
    plain_body = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        required=False,
        label="Plain-text body",
        help_text="Leave blank to auto-derive from the HTML body.",
    )
    reserved_for = forms.DateTimeField(
        required=False,
        label="Send at (optional)",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        help_text="Leave blank to send immediately. KNOWN LIMITATION: no background "
        "scheduler exists yet, so a future time only marks the rows Queued and does "
        "NOT send them — nothing currently drains scheduled sends.",
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["teams"].queryset = (
            Team.objects.filter(league__tournament=tournament)
            .select_related("league")
            .order_by("league__abbrev", "name")
        )


class MailTemplateForm(forms.ModelForm):
    """Create/edit a tournament-scoped (non-system) MailTemplate.
    ``tournament``/``is_system`` are set by the view, not exposed here —
    system templates are never editable through this form (see
    core.mail_views.MailTemplateEditView)."""

    class Meta:
        model = MailTemplate
        fields = ["name", "subject", "html_body"]
        widgets = {
            "html_body": forms.Textarea(
                attrs={
                    "rows": 12,
                    "data-rich-text": "true",
                    "data-placeholder": "Write the template…",
                }
            )
        }

    def clean_html_body(self):
        return sanitize_host_html(self.cleaned_data.get("html_body", ""))
