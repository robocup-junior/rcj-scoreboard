"""Domain helpers for soccer robot inspection."""

import datetime
import logging
import re
import zoneinfo

from django.utils import timezone

logger = logging.getLogger(__name__)

_MAC_HEX_RE = re.compile(r"[0-9A-Fa-f]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """Normalise a MAC to uppercase colon-separated form.

    Accepts colon/dash/dot/space/no separators. If the input does not
    contain exactly 12 hex digits, returns the stripped uppercase string
    unchanged; ``Module.save()`` then runs the field's MAC validator,
    which rejects it.
    """
    hex_only = "".join(_MAC_HEX_RE.findall(raw)).upper()
    if len(hex_only) == 12:
        return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))
    return raw.strip().upper()


def ensure_robots(team):
    """Create Robot rows 1..robots_per_team for ``team``, idempotently.

    Returns the team's robots ordered by number. If the team's league has no
    inspection profile, creates nothing and returns an empty queryset.
    Never deletes — lowering robots_per_team leaves surplus robots in place.
    """
    from soccer.models import Robot

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return Robot.objects.none()
    for number in range(1, profile.robots_per_team + 1):
        Robot.objects.get_or_create(team=team, number=number)
    return team.robots.order_by("number")


def tournament_today(tournament) -> datetime.date:
    """Current date in the tournament's IANA timezone (UTC fallback)."""
    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        # Mirrors soccer/views.py: the model validates timezone, but a manual
        # DB edit / fixture corruption can persist an invalid string. Fall
        # back to UTC so the page stays usable, but surface the bad value.
        logger.warning(
            "Tournament %s has invalid timezone %r; falling back to UTC",
            tournament.slug,
            tournament.timezone,
        )
        tz = zoneinfo.ZoneInfo("UTC")
    return timezone.now().astimezone(tz).date()


def suggest_result(passed_values):
    """Suggest an overall Result from per-criterion pass flags.

    Any explicit False -> FAIL; otherwise PASS. None (unmeasured) does not
    fail the suggestion. The inspector may override to CONDITIONAL in the UI.
    """
    from soccer.models import Inspection

    if any(p is False for p in passed_values):
        return Inspection.Result.FAIL
    return Inspection.Result.PASS


def team_inspection_status(team, date) -> str:
    """Soft inspection status for all of a team's robots on ``date``.

    Returns:
      "missing" — team has no robots, or any robot lacks a record that day
      "failed"  — all robots have records but at least one is FAIL
      "ok"      — every robot has a PASS or CONDITIONAL record that day
    """
    from soccer.models import Inspection

    robots = list(team.robots.all())
    if not robots:
        return "missing"
    results = []
    for robot in robots:
        insp = robot.inspections.filter(inspection_date=date).first()
        if insp is None:
            return "missing"
        results.append(insp.result)
    if any(r == Inspection.Result.FAIL for r in results):
        return "failed"
    return "ok"
