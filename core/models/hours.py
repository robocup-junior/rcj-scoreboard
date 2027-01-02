"""Tournament timezones and daily playing hours, shared by the models."""

import datetime
import logging
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)


def validate_timezone(value):
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError, KeyError, ValueError:
        raise ValidationError(
            _("'%(zone)s' is not a valid IANA timezone.") % {"zone": value}
        ) from None


@dataclass(frozen=True)
class TimeWindow:
    """Daily playing hours, naive times in the tournament's timezone."""

    starts_at: datetime.time
    ends_at: datetime.time

    def __str__(self):
        return f"{self.starts_at:%H:%M}-{self.ends_at:%H:%M}"


def _day_window_constraint(prefix):
    """Both day bounds or neither, and the day ends after it starts."""
    return models.CheckConstraint(
        condition=(
            models.Q(day_starts_at__isnull=True, day_ends_at__isnull=True)
            | models.Q(
                day_starts_at__isnull=False,
                day_ends_at__isnull=False,
                day_ends_at__gt=models.F("day_starts_at"),
            )
        ),
        name=f"{prefix}_day_window_valid",
    )


def _day_window_errors(starts_at, ends_at) -> dict[str, str]:
    """Friendly ``clean()`` errors for the rule ``_day_window_constraint`` enforces."""
    if starts_at is None and ends_at is None:
        return {}
    if starts_at is None:
        return {"day_starts_at": _("Set when the day starts too, or clear both.")}
    if ends_at is None:
        return {"day_ends_at": _("Set when the day ends too, or clear both.")}
    if ends_at <= starts_at:
        return {"day_ends_at": _("The day must end after it starts.")}
    return {}


def _time_window(obj) -> TimeWindow | None:
    if obj.day_starts_at is None or obj.day_ends_at is None:
        return None
    return TimeWindow(obj.day_starts_at, obj.day_ends_at)


def tournament_tz(tournament) -> ZoneInfo:
    """The tournament's zone; a corrupt stored value falls back to UTC with a warning."""
    try:
        return ZoneInfo(tournament.timezone)
    except ZoneInfoNotFoundError, KeyError, ValueError:  # what validate_timezone rejects
        logger.warning(
            "Tournament %s has invalid timezone %r; falling back to UTC",
            tournament.slug,
            tournament.timezone,
        )
        return ZoneInfo("UTC")
