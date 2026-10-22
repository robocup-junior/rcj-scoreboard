import zoneinfo

from django import forms

from core.models import Region
from core.scopes import can_create_tournament_in_region

TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())


class RegionPickerMixin:
    """Scope the ``region`` field to regions ``user`` administers; ``clean_region`` re-checks."""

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
