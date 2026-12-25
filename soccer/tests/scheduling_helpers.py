"""Builders shared by the scheduling / referee test modules."""

import datetime
import zoneinfo

from core.tests.factories import FieldFactory
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)

MIN25 = datetime.timedelta(minutes=25)


def slot_25(tournament):
    """A 25-minute slot grid, so the tests below can count in 25 minutes."""
    template = tournament.schedule_template
    template.default_match_duration = MIN25
    template.save()


def at(tournament, hour, minute=0):
    """Aware datetime on the tournament's first day, in its timezone."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return datetime.datetime.combine(tournament.start_date, datetime.time(hour, minute), tzinfo=tz)


def open_field(tournament, *, start=datetime.time(9), end=datetime.time(12), **kwargs):
    """A field with one availability window on the tournament's first day."""
    field = FieldFactory(tournament=tournament, **kwargs)
    FieldAvailabilityFactory(field=field, starts_at=start, ends_at=end)
    return field


def eligible_referee(league, *, starts_at=None, ends_at=None, **kwargs):
    """League-eligible referee, available 08:00-14:00 on day one unless overridden."""
    tournament = league.tournament
    ref = RefereeFactory(tournament=tournament, **kwargs)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    PersonAvailabilityFactory(
        referee=ref,
        starts_at=starts_at or at(tournament, 8),
        ends_at=ends_at or at(tournament, 14),
    )
    return ref


def pending_match(stage, **kwargs):
    """Unscheduled 25-minute match (teams default to fresh teams in the stage's league)."""
    kwargs = {"scheduled_start": None, "field": None, "duration": MIN25, **kwargs}
    return MatchFactory(stage=stage, **kwargs)


def scheduled_match(stage, *, start=None, **kwargs):
    """25-minute match scheduled at 09:00 on day one unless ``start`` is given."""
    kwargs.setdefault("duration", MIN25)
    start = start or at(stage.league.tournament, 9)
    return MatchFactory(stage=stage, scheduled_start=start, **kwargs)


def with_referees(stage, count):
    """``stage``, with ``count`` referees asked for on each match (the tournament's setting)."""
    template = stage.league.tournament.schedule_template
    template.referees_per_match = count
    template.save(update_fields=["referees_per_match"])
    return stage
