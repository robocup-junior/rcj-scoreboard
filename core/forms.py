"""Forms for core HTML views (issue #10)."""

import re
import zoneinfo

from django import forms

from core.models import League, Region, Stage, Tournament
from core.scopes import can_create_tournament_in_region

# v1 exception — first and only core -> soccer import in the codebase.
# Bounded to this module. The day a second league app lands (e.g. rescue
# or quiz), #38's registry pattern replaces this import with a pluggable
# lookup; until then duplicating the three constants into a core-owned
# list would be busywork with a drift-detection test as its only value.
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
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
