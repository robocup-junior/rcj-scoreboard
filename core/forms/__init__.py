import zoneinfo

from django import forms
from django.db.models import BLANK_CHOICE_DASH

from core.regions import region_choices
from core.scopes import can_create_tournament_in_region

TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())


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
        self.fields["region"].choices = admin_region_choices(user)

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError("You are not a region admin of the selected region.")
        return region
