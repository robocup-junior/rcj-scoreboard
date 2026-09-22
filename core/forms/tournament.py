import re

from django import forms

from core.forms import TIMEZONE_CHOICES
from core.models import League, Region, Stage, StageEntry, Team, Tournament
from core.scopes import can_create_tournament_in_region
from soccer.models import _SOCCER_TYPE_FIELD as _STAGE_TYPE_CONFIG_FIELD
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    SoccerStageConfig,
    max_rounds_for,
)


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

    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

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
            "points_win",
            "points_draw",
            "points_loss",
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

    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)


class LeagueForm(forms.ModelForm):
    """Create or edit a league (same shape for both).

    ``tournament`` and ``order`` are set by the view, not the form:
    hidden fields would be tamperable via devtools; view-level
    assignment is the authoritative boundary.

    ``abbrev`` is redeclared as a plain CharField (no inherited regex
    validator) so ``clean_abbrev`` can uppercase the input first,
    then validate. Django runs field-level validators before
    ``clean_<field>``, so keeping the model's ``RegexValidator`` on
    the form field would reject lowercase input before we had a
    chance to coerce it.

    ``clean_abbrev`` must uppercase: ``ModelForm.validate_unique()``
    runs before ``save()`` and queries against the ``Upper(abbrev)``
    functional unique index (``core_league_tournament_abbrev_ci_uniq``).
    If ``validate_unique`` saw ``"ir"`` while the DB already held
    ``"IR"`` for another row, the duplicate check would miss and
    ``IntegrityError`` would only surface at save-time. Coercing in
    ``clean_abbrev`` keeps the duplicate check precise.

    ``League.save()`` also uppercases, for direct-ORM callers that
    bypass this form (admin, shell, bulk imports). Both layers are
    deliberate.
    """

    abbrev = forms.CharField(max_length=10)

    # Per-league scoring (#102). Points overrides are optional — blank inherits
    # the tournament's scheme. All are declared explicitly (required=False) so a
    # caller that omits them (e.g. a minimal POST) stays valid; bye_home_goals
    # then falls back to the league's current value / model default.
    points_win = forms.IntegerField(
        required=False, min_value=0, help_text="Win points. Blank inherits the tournament's value."
    )
    points_draw = forms.IntegerField(
        required=False, min_value=0, help_text="Draw points. Blank inherits the tournament's value."
    )
    points_loss = forms.IntegerField(
        required=False, min_value=0, help_text="Loss points. Blank inherits the tournament's value."
    )
    bye_home_goals = forms.IntegerField(
        required=False,
        min_value=0,
        help_text="Goals credited to the team that gets a bye (the other side gets 0).",
    )

    class Meta:
        model = League
        fields = ["name", "abbrev", "points_win", "points_draw", "points_loss", "bye_home_goals"]

    def clean_bye_home_goals(self):
        # Non-null column: an omitted/blank value keeps the current value on
        # edit, or the model default (10) on create, rather than writing NULL.
        value = self.cleaned_data.get("bye_home_goals")
        if value is None:
            return self.instance.bye_home_goals
        return value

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
