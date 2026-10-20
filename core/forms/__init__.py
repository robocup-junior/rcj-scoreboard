import zoneinfo

from django.db.models import BLANK_CHOICE_DASH

from core.regions import region_choices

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
