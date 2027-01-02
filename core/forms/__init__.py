import zoneinfo

from django import forms
from django.db.models import BLANK_CHOICE_DASH

from core.concurrency import TokenFormMixin as TokenFormMixin
from core.regions import canonical_timezone, region_choices, timezone_regions
from core.scopes import can_create_tournament_in_region
from core.web.widgets import PickList

#: The image file types a picture upload accepts.
PICTURE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})


def _zones_by_area():
    """Zone choices grouped by their area ("Europe/Berlin" is in "Europe"); "UTC" is in "Other"."""
    areas: dict[str, list] = {}
    for tz in sorted(zoneinfo.available_timezones()):
        areas.setdefault(tz.partition("/")[0] if "/" in tz else "Other", []).append((tz, tz))
    return list(areas.items())


TIMEZONE_CHOICES = _zones_by_area()


class TimezoneField(forms.ChoiceField):
    """A time-zone choice that also accepts a legacy IANA name and stores its canonical one."""

    def __init__(self, **kwargs):
        kwargs.setdefault("choices", TIMEZONE_CHOICES)
        kwargs.setdefault("widget", PickList(single=True, rows=8, label="Time zone"))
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


def suggested_region_timezones(region_field):
    """Browser-zone suggestions for a region field (js/tournament_create.js, via json_script)."""
    return timezone_regions(slug for slug, _ in region_field.choices if slug)


#: What a region pick list says while nothing is picked: the region is required, so not "None".
REGION_PROMPT = "Choose a region"


class RegionPickerMixin:
    """Scope the ``region`` field to regions ``user`` administers; ``clean_region`` re-checks.
    Someone with one region on offer starts with it picked."""

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._user = user
        region = self.fields["region"]
        region.choices = admin_region_choices(user)
        offered = [slug for slug, _ in region.choices if slug]
        if len(offered) == 1 and not self.initial.get("region"):
            self.initial["region"] = offered[0]
        self.region_timezones = suggested_region_timezones(region)

    def clean_region(self):
        region = self.cleaned_data["region"]
        if not can_create_tournament_in_region(self._user, region):
            raise forms.ValidationError("You are not a region admin of the selected region.")
        return region
