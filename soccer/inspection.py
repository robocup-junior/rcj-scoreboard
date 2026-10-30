"""Domain helpers for soccer robot inspection: MAC normalisation, robot rows, day statuses."""

import datetime
import re
import zoneinfo

from django.db.models import Q
from django.utils import timezone

from core.models import tournament_tz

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


def _status(result, cleared_at=None) -> str:
    """``"missing"`` (no record), ``"failed"``, ``"conditional"`` (open) or ``"ok"``.

    A Conditional whose conditions were all met, or that the committee cleared, counts as ok.
    """
    from soccer.models import Inspection

    if result is None:
        return "missing"
    if result == Inspection.Result.CONDITIONAL:
        return "ok" if cleared_at is not None else "conditional"
    return "ok" if result in Inspection.OK_RESULTS else "failed"


# Worst first: the team's status is its worst robot's.
_STATUS_RANK = ("missing", "failed", "conditional", "ok")


def _worst(statuses) -> str:
    present = set(statuses)
    return next((status for status in _STATUS_RANK if status in present), "ok")


def team_inspection_statuses(pairs, profile_by_team) -> dict:
    """Batch ``(team_id, date) -> "ok" | "conditional" | "failed" | "missing"`` in two queries.

    A team is "ok" when every fielded robot (``number <= robots_per_team``) has a Pass (or a
    cleared Conditional) on the day, "conditional" when all are recorded and one has an open
    Conditional, "failed" when all are recorded but one failed (worse than conditional), and
    "missing" otherwise (no profile, an unminted robot, or a robot without a record).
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
        (robot_id, date): (result, cleared_at)
        for robot_id, date, result, cleared_at in Inspection.objects.filter(
            robot_id__in=robot_ids, inspection_date__in=dates
        ).values_list("robot_id", "inspection_date", "result", "cleared_at")
    }

    statuses = {}
    for team_id, date in pairs:
        profile = profile_by_team.get(team_id)
        needed = profile.robots_per_team if profile else 0
        fielded = [rid for rid, number in robots_by_team.get(team_id, []) if number <= needed]
        day = [_status(*results.get((rid, date), (None, None))) for rid in fielded]
        if profile is None or len(fielded) < needed or "missing" in day:
            statuses[(team_id, date)] = "missing"
        else:
            statuses[(team_id, date)] = _worst(day)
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
        (inspection.robot.team_id, inspection.robot.number): inspection
        for inspection in Inspection.objects.filter(
            robot__team__in=teams, robot__number__lte=profile.robots_per_team, inspection_date=date
        ).select_related("robot")
    }
    by_team = {}
    for team in teams:
        robots = by_team[team.pk] = []
        for number in range(1, profile.robots_per_team + 1):
            inspection = records.get((team.pk, number))
            status = _status(
                inspection.result if inspection else None,
                inspection.cleared_at if inspection else None,
            )
            robots.append(
                {
                    "robot": number,
                    "status": status,
                    "note": (inspection.notes if inspection else "") or "",
                }
            )
    return by_team


def rollup_status(robots) -> str:
    """The team status for ``team_inspection_robots()`` rows, as ``team_inspection_statuses()``."""
    statuses = {row["status"] for row in robots}
    if not robots or "missing" in statuses:
        return "missing"
    return _worst(statuses)


def team_inspection_notes(team, date) -> list:
    """``[{"robot", "note"}, ...]`` for fielded robots with a non-empty note on ``date``."""
    return [
        {"robot": row["robot"], "note": row["note"]}
        for row in team_inspection_robots(team, date)
        if row["note"]
    ]


def sync_conditions(inspection, lines) -> bool:
    """Make ``inspection``'s conditions ``lines``, keeping the met state of unchanged texts.

    Removed conditions are deleted and new ones added, each row on its own so the audit log
    sees them. Returns True when a condition was added.
    """
    existing = {c.text.casefold(): c for c in inspection.conditions.all()}
    wanted = {line.casefold() for line in lines}
    for key, condition in existing.items():
        if key not in wanted:
            condition.delete()
    added = False
    for position, line in enumerate(lines):
        condition = existing.get(line.casefold())
        if condition is None:
            inspection.conditions.create(text=line, position=position)
            added = True
        elif condition.position != position:
            condition.position = position
            condition.save(update_fields=["position"])
    return added


def clear_if_all_met(inspection, *, user=None, now=None) -> bool:
    """Auto-clear an open Conditional once every condition is met; True when it was cleared."""
    if not inspection.is_open_conditional:
        return False
    conditions = list(inspection.conditions.all())
    if not conditions or any(not c.is_met for c in conditions):
        return False
    inspection.cleared_at = now or timezone.now()
    inspection.cleared_by = user
    inspection.cleared_how = "conditions_met"
    inspection.save(update_fields=["cleared_at", "cleared_by", "cleared_how", "updated_at"])
    return True
