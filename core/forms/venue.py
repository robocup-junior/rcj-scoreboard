from django import forms

from core.models import Venue
from soccer.models import (
    VenueAvailability,
)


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
