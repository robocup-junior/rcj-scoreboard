"""Domain helpers for robot inspection: robot rows and the tournament's day."""

import datetime
import zoneinfo

from django.utils import timezone

from core.models import tournament_tz


def mint_robots(teams, profile) -> None:
    """Create any missing Robot rows 1..robots_per_team for ``teams``; one read when none are.

    Each insert still goes through get_or_create so it is audited and a concurrent mint is harmless.
    """
    from inspection.models import Robot

    existing = set(
        Robot.objects.filter(team__in=teams, number__lte=profile.robots_per_team).values_list(
            "team_id", "number"
        )
    )
    for team in teams:
        for number in range(1, profile.robots_per_team + 1):
            if (team.pk, number) not in existing:
                Robot.objects.get_or_create(team=team, number=number)


def tournament_today(tournament) -> datetime.date:
    return timezone.now().astimezone(tournament_tz(tournament)).date()


def day_bounds(date: datetime.date, tz: zoneinfo.ZoneInfo) -> tuple:
    """Aware ``[start, end)`` of ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)
