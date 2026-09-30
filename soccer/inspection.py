"""Domain helpers for soccer robot inspection: MAC normalisation, robot rows, day statuses."""

import datetime
import logging
import re
import zoneinfo

from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

_MAC_SEPARATOR_RE = re.compile(r"[:\-.\s]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """``AA:BB:..`` for 12 hex digits with common separators; else stripped/upper for the validator.

    Hex is never harvested out of surrounding junk.
    """
    stripped = raw.strip().upper()
    candidate = _MAC_SEPARATOR_RE.sub("", stripped)
    if re.fullmatch(r"[0-9A-F]{12}", candidate):
        return ":".join(candidate[i : i + 2] for i in range(0, 12, 2))
    return stripped


def ensure_robots(team):
    """Idempotently create Robot rows 1..robots_per_team and return the fielded ones.

    Never deletes: lowering the profile keeps surplus rows (and their history) but
    they stop being returned or counted.
    """
    from soccer.models import Robot

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return Robot.objects.none()
    mint_robots([team], profile)
    return team.robots.filter(number__lte=profile.robots_per_team).order_by("number")


def mint_robots(teams, profile) -> None:
    """Create any missing Robot rows 1..robots_per_team for ``teams``; one read when none are.

    Each insert still goes through get_or_create so it is audited and a concurrent mint is harmless.
    """
    from soccer.models import Robot

    existing = set(
        Robot.objects.filter(team__in=teams, number__lte=profile.robots_per_team).values_list(
            "team_id", "number"
        )
    )
    for team in teams:
        for number in range(1, profile.robots_per_team + 1):
            if (team.pk, number) not in existing:
                Robot.objects.get_or_create(team=team, number=number)


def tournament_tz(tournament) -> zoneinfo.ZoneInfo:
    """The tournament's zone; a corrupt stored value falls back to UTC with a warning."""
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
    """Aware ``[start, end)`` of ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)


def first_match_starts(team_ids, date, tz) -> dict:
    """``{team_id: earliest scheduled_start}`` on ``date`` in ``tz``, in one query.

    Byes and cancelled matches don't count; teams without a match that day are absent.
    """
    from soccer.models import Match

    team_ids = list(team_ids)
    start, end = day_bounds(date, tz)
    matches = (
        Match.objects.filter(scheduled_start__gte=start, scheduled_start__lt=end, is_bye=False)
        .filter(Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids))
        .exclude(status=Match.Status.CANCELLED)
        .order_by("scheduled_start")
        .values_list("home_team_id", "away_team_id", "scheduled_start")
    )
    starts = {}
    for home_id, away_id, scheduled_start in matches:
        starts.setdefault(home_id, scheduled_start)
        starts.setdefault(away_id, scheduled_start)
    return starts


def _status(result) -> str:
    from soccer.models import Inspection

    if result is None:
        return "missing"
    return "ok" if result in Inspection.OK_RESULTS else "failed"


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
        needed = profile.robots_per_team if profile else 0
        fielded = [rid for rid, number in robots_by_team.get(team_id, []) if number <= needed]
        day = [_status(results.get((rid, date))) for rid in fielded]
        if profile is None or len(fielded) < needed or "missing" in day:
            statuses[(team_id, date)] = "missing"
        else:
            statuses[(team_id, date)] = "failed" if "failed" in day else "ok"
    return statuses


def team_inspection_status(team, date) -> str:
    profile = getattr(team.league, "inspection_profile", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_robots(team, date) -> list:
    """``[{"robot", "status", "note"}, ...]`` for fielded robots 1..N; ``[]`` without a profile."""
    profile = getattr(team.league, "inspection_profile", None)
    return league_inspection_robots([team], profile, date)[team.pk]


def league_inspection_robots(teams, profile, date) -> dict:
    """``{team_id: team_inspection_robots(team, date)}`` for teams sharing ``profile``, in one query."""
    from soccer.models import Inspection

    if profile is None:
        return {team.pk: [] for team in teams}
    records = {
        (team_id, number): (result, notes)
        for team_id, number, result, notes in Inspection.objects.filter(
            robot__team__in=teams, robot__number__lte=profile.robots_per_team, inspection_date=date
        ).values_list("robot__team_id", "robot__number", "result", "notes")
    }
    by_team = {}
    for team in teams:
        robots = by_team[team.pk] = []
        for number in range(1, profile.robots_per_team + 1):
            result, notes = records.get((team.pk, number), (None, ""))
            robots.append({"robot": number, "status": _status(result), "note": notes or ""})
    return by_team


def rollup_status(robots) -> str:
    """The team status for ``team_inspection_robots()`` rows, as ``team_inspection_statuses()``."""
    statuses = {row["status"] for row in robots}
    if not robots or "missing" in statuses:
        return "missing"
    return "failed" if "failed" in statuses else "ok"


def team_inspection_notes(team, date) -> list:
    """``[{"robot", "note"}, ...]`` for fielded robots with a non-empty note on ``date``."""
    return [
        {"robot": row["robot"], "note": row["note"]}
        for row in team_inspection_robots(team, date)
        if row["note"]
    ]
