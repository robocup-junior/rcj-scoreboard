"""Domain helpers for soccer robot inspection."""

import datetime
import logging
import re
import zoneinfo

from django.utils import timezone

logger = logging.getLogger(__name__)

_MAC_SEPARATOR_RE = re.compile(r"[:\-.\s]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """Normalise a MAC to uppercase colon-separated form.

    Accepts colon/dash/dot/space/no separators. Anything else — including
    inputs that merely *contain* 12 hex digits among other characters —
    is returned stripped/uppercased but otherwise unchanged, so the
    field's MAC validator rejects it. Harvesting hex from arbitrary junk
    (e.g. "xxA1B2C3D4E5F6yy") would make copy-paste contamination
    indistinguishable from an intentional MAC.
    """
    stripped = raw.strip()
    candidate = _MAC_SEPARATOR_RE.sub("", stripped)
    if re.fullmatch(r"[0-9A-Fa-f]{12}", candidate):
        candidate = candidate.upper()
        return ":".join(candidate[i : i + 2] for i in range(0, 12, 2))
    return stripped.upper()


def ensure_robots(team):
    """Create Robot rows 1..robots_per_team for ``team``, idempotently.

    Returns the team's *fielded* robots (number <= robots_per_team) ordered
    by number. If the team's league has no inspection profile, creates
    nothing and returns an empty queryset. Never deletes — lowering
    robots_per_team keeps surplus rows (and their inspection history) in
    the database, but they stop being returned here, counted by
    team_inspection_status, or resolvable via robot URLs; Django admin is
    the recovery path for removing them outright.
    """
    from soccer.models import Robot

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return Robot.objects.none()
    for number in range(1, profile.robots_per_team + 1):
        Robot.objects.get_or_create(team=team, number=number)
    return team.robots.filter(number__lte=profile.robots_per_team).order_by("number")


def tournament_tz(tournament) -> zoneinfo.ZoneInfo:
    """The tournament's IANA timezone (UTC fallback)."""
    try:
        return zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        # Mirrors soccer/views.py: the model validates timezone, but a manual
        # DB edit / fixture corruption can persist an invalid string. Fall
        # back to UTC so the page stays usable, but surface the bad value.
        logger.warning(
            "Tournament %s has invalid timezone %r; falling back to UTC",
            tournament.slug,
            tournament.timezone,
        )
        return zoneinfo.ZoneInfo("UTC")


def tournament_today(tournament) -> datetime.date:
    """Current date in the tournament's IANA timezone (UTC fallback)."""
    return timezone.now().astimezone(tournament_tz(tournament)).date()


def day_bounds(date: datetime.date, tz: zoneinfo.ZoneInfo) -> tuple:
    """Aware [start, end) datetimes spanning ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)


def team_inspection_status(team, date) -> str:
    """Soft inspection status for a team's fielded robots on ``date``.

    Only robots within the profile's robots_per_team count — surplus rows
    left behind by lowering the profile (see ensure_robots) must not flag
    the team forever.

    Returns:
      "missing" — no profile/robots, or any fielded robot lacks a record
      "failed"  — all fielded robots have records but at least one is FAIL
      "ok"      — every fielded robot has a PASS or CONDITIONAL record
    """
    from soccer.models import Inspection

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return "missing"
    robots = list(team.robots.filter(number__lte=profile.robots_per_team))
    if not robots:
        return "missing"
    # One query for the day's records of all robots — (robot, date) is
    # unique, so one row per robot at most. Callers invoke this per team
    # in a loop (dashboard, match grid), so per-robot queries multiply.
    results = dict(
        Inspection.objects.filter(robot__in=robots, inspection_date=date).values_list(
            "robot_id", "result"
        )
    )
    if len(results) < len(robots):
        return "missing"
    if any(r not in Inspection.OK_RESULTS for r in results.values()):
        return "failed"
    return "ok"
