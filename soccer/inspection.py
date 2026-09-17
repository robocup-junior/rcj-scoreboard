"""Domain helpers for soccer robot inspection: MAC normalisation, robot rows, day statuses."""

import datetime
import logging
import re
import zoneinfo

from django.utils import timezone

logger = logging.getLogger(__name__)

_MAC_SEPARATOR_RE = re.compile(r"[:\-.\s]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """Uppercase colon-separated MAC for 12 hex digits with any common separator.

    Anything else is returned stripped/uppercased so the field validator rejects
    it; hex is never harvested out of surrounding junk.
    """
    stripped = raw.strip()
    candidate = _MAC_SEPARATOR_RE.sub("", stripped)
    if re.fullmatch(r"[0-9A-Fa-f]{12}", candidate):
        candidate = candidate.upper()
        return ":".join(candidate[i : i + 2] for i in range(0, 12, 2))
    return stripped.upper()


def ensure_robots(team):
    """Idempotently create Robot rows 1..robots_per_team and return the fielded ones.

    Never deletes: lowering the profile keeps surplus rows (and their history) but
    they stop being returned or counted.
    """
    from soccer.models import Robot

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return Robot.objects.none()
    for number in range(1, profile.robots_per_team + 1):
        Robot.objects.get_or_create(team=team, number=number)
    return team.robots.filter(number__lte=profile.robots_per_team).order_by("number")


def tournament_tz(tournament) -> zoneinfo.ZoneInfo:
    """The tournament's IANA timezone; a corrupt stored value falls back to UTC with a warning."""
    try:
        return zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        logger.warning(
            "Tournament %s has invalid timezone %r; falling back to UTC",
            tournament.slug,
            tournament.timezone,
        )
        return zoneinfo.ZoneInfo("UTC")


def tournament_today(tournament) -> datetime.date:
    return timezone.now().astimezone(tournament_tz(tournament)).date()


def day_bounds(date: datetime.date, tz: zoneinfo.ZoneInfo) -> tuple:
    """Aware ``[start, end)`` spanning ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)


def team_inspection_statuses(pairs, profile_by_team) -> dict:
    """Batch ``(team_id, date) -> "ok" | "failed" | "missing"`` in two queries.

    A team is "ok" when every fielded robot (``number <= robots_per_team``) has a
    PASS/CONDITIONAL record on the day, "failed" when all are recorded but one failed,
    and "missing" otherwise (no profile, an unminted robot, or a robot without a record).
    """
    from soccer.models import Inspection, Robot

    pairs = set(pairs)
    team_ids = {team_id for team_id, _ in pairs}
    dates = {date for _, date in pairs}
    robots_by_team = {}
    for team_id, robot_id, number in Robot.objects.filter(team_id__in=team_ids).values_list(
        "team_id", "id", "number"
    ):
        robots_by_team.setdefault(team_id, []).append((robot_id, number))
    robot_ids = [rid for robots in robots_by_team.values() for rid, _ in robots]
    results = {
        (robot_id, date): result
        for robot_id, date, result in Inspection.objects.filter(
            robot_id__in=robot_ids, inspection_date__in=dates
        ).values_list("robot_id", "inspection_date", "result")
    }

    statuses = {}
    for team_id, date in pairs:
        profile = profile_by_team.get(team_id)
        fielded = [
            rid
            for rid, number in robots_by_team.get(team_id, [])
            if profile is not None and number <= profile.robots_per_team
        ]
        day_results = [results.get((rid, date)) for rid in fielded]
        if profile is None or len(fielded) < profile.robots_per_team or None in day_results:
            statuses[(team_id, date)] = "missing"
        elif any(r not in Inspection.OK_RESULTS for r in day_results):
            statuses[(team_id, date)] = "failed"
        else:
            statuses[(team_id, date)] = "ok"
    return statuses


def team_inspection_status(team, date) -> str:
    profile = getattr(team.league, "inspection_profile", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_robots(team, date) -> list:
    """``[{"robot", "status", "note"}, ...]`` for fielded robots 1..N; ``[]`` without a profile."""
    from soccer.models import Inspection

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return []
    records = {
        number: (result, notes)
        for number, result, notes in Inspection.objects.filter(
            robot__team=team,
            robot__number__lte=profile.robots_per_team,
            inspection_date=date,
        ).values_list("robot__number", "result", "notes")
    }
    robots = []
    for number in range(1, profile.robots_per_team + 1):
        result, notes = records.get(number, (None, ""))
        status = (
            "missing" if result is None else "ok" if result in Inspection.OK_RESULTS else "failed"
        )
        robots.append({"robot": number, "status": status, "note": notes or ""})
    return robots


def team_inspection_notes(team, date) -> list:
    """``[{"robot", "note"}, ...]`` for fielded robots with a non-empty note on ``date``."""
    return [
        {"robot": row["robot"], "note": row["note"]}
        for row in team_inspection_robots(team, date)
        if row["note"]
    ]
