import json
import zoneinfo

from django import forms
from django.db.models import BLANK_CHOICE_DASH

from core.concurrency import TokenFormMixin as TokenFormMixin
from core.regions import canonical_timezone, region_choices, timezone_regions
from core.scopes import can_create_tournament_in_region

#: The image file types a picture upload accepts.
PICTURE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})

TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())


class TimezoneField(forms.ChoiceField):
    """A time-zone choice that also accepts a legacy IANA name and stores its canonical one."""

    def __init__(self, **kwargs):
        kwargs.setdefault("choices", TIMEZONE_CHOICES)
        super().__init__(**kwargs)

    def to_python(self, value):
        value = super().to_python(value)
        if value and not self.valid_value(value):
            canonical = canonical_timezone(value)
            if self.valid_value(canonical):
                return canonical
        return value


def admin_region_choices(user):
    """Choices for the regions ``user`` administers (all of them for a superuser)."""
    if user is None or not user.is_authenticated:
        return BLANK_CHOICE_DASH
    choices = region_choices()
    if not user.is_superuser:
        from core.models import RegionAdmin

        mine = set(RegionAdmin.objects.filter(user=user).values_list("region", flat=True))
        choices = [choice for choice in choices if choice[0] in mine]
    return BLANK_CHOICE_DASH + choices


class RegionPickerMixin:
    """Scope the ``region`` field to regions ``user`` administers; ``clean_region`` re-checks."""

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        region = self.fields["region"]
        region.choices = admin_region_choices(user)
        # Regions to suggest by browser timezone (js/tournament_create.js); on every render,
        # as it keeps the choice.
        zones = timezone_regions(slug for slug, _ in region.choices if slug)
        if zones:
            region.widget.attrs["data-region-timezones"] = json.dumps(zones)

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError("You are not a region admin of the selected region.")
        return region
