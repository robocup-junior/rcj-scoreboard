"""Forms for core HTML views (issue #10)."""

import re
import zoneinfo

from django import forms

from core.models import League, Region, Tournament
from core.scopes import can_create_tournament_in_region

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


class LeagueCreateForm(forms.ModelForm):
    """Create a new league within a tournament.

    The ``tournament`` and ``order`` fields are set by the view, not
    the form — hidden fields would be tamperable via devtools; view-
    level assignment is the authoritative boundary. The model-level
    unique constraints on (tournament, Upper(abbrev)) and
    (tournament, name) surface duplicates as form errors; the narrow
    concurrent-insert race window is caught as IntegrityError by the
    view.

    ``abbrev`` is redeclared as a plain CharField (no inherited regex
    validator) so that ``clean_abbrev`` can uppercase the input first,
    then validate the result. Django runs field-level validators before
    ``clean_<field>``, so keeping the model's ``RegexValidator`` on the
    form field would reject lowercase input before we had a chance to
    coerce it.

    Why ``clean_abbrev`` must uppercase (not just ``League.save()``):
    ``ModelForm.validate_unique()`` runs *before* ``save()`` — it
    queries the DB to check for duplicates. The unique index is
    functional on ``Upper(abbrev)``
    (``core_league_tournament_abbrev_ci_uniq``).  If
    ``validate_unique`` sees ``"ir"`` while the DB already holds
    ``"IR"`` for another row, the duplicate check misses and an
    ``IntegrityError`` only surfaces at save-time in the view.
    Coercing in ``clean_abbrev`` ensures ``validate_unique`` uses the
    canonical upper form so duplicates surface as a clean form-field
    error instead.

    ``League.save()`` still uppercases independently for direct-ORM
    callers (Django admin, shell sessions, bulk imports) that bypass
    this form.  Both layers are deliberate.
    """

    # Redeclare without the model's RegexValidator so we can uppercase
    # the value in clean_abbrev before the pattern check runs.
    abbrev = forms.CharField(max_length=10)

    class Meta:
        model = League
        fields = ["name", "abbrev"]

    def clean_abbrev(self):
        # Uppercase before validate_unique runs: the unique index is
        # functional on Upper(abbrev), so validate_unique must see the
        # canonical upper form or duplicate checks will miss.
        # (League.save() also uppercases for direct-ORM callers; both
        # layers are intentional — see class docstring.)
        abbrev = self.cleaned_data["abbrev"].upper()
        if not re.fullmatch(r"[A-Z0-9]+", abbrev):
            raise forms.ValidationError("Use uppercase letters and digits only.")
        return abbrev


class LeagueUpdateForm(LeagueCreateForm):
    """Edit an existing league. Same fields as create."""

    class Meta(LeagueCreateForm.Meta):
        pass
