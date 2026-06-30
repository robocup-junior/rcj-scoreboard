"""Forms for core HTML views."""

import datetime
import re
import zoneinfo

from django import forms
from django.utils import timezone as dj_timezone
from django_countries import countries

from core.models import League, Region, Stage, StageEntry, Team, Tournament, Venue
from core.scopes import can_create_tournament_in_region

# The stage-type choices live in the soccer app because stage types
# are app-specific. Importing them here is the only place core depends
# on soccer; keep it bounded to this module. If a second league app
# ever ships, replace this import with a registry.
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    VenueAvailability,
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

    timezone = forms.ChoiceField(choices=_TIMEZONE_CHOICES)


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

    class Meta:
        model = League
        fields = ["name", "abbrev"]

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
    """

    stage_type = forms.ChoiceField(choices=_STAGE_TYPE_CHOICES)

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]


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
    is_public = forms.BooleanField(required=False, initial=False)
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
