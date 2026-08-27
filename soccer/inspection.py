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


def parse_view_date(raw, today: datetime.date) -> datetime.date:
    """Tolerant ``?date=<ISO>`` parsing for the inspection views.

    Absent or junk input falls back to ``today`` (no error) — mirrors
    MatchResultsEntryView's tolerant parsing.
    """
    if not raw:
        return today
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        return today


def day_bounds(date: datetime.date, tz: zoneinfo.ZoneInfo) -> tuple:
    """Aware [start, end) datetimes spanning ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)


def team_inspection_statuses(pairs, profile_by_team) -> dict:
    """Batch form of :func:`team_inspection_status`.

    Resolves every ``(team_id, date)`` pair in ``pairs`` with two queries
    total (robots, inspections) — the results-entry grid asks about
    teams x match-days pairs, and the per-pair helper's queries multiply
    on the busiest editor page.

    ``profile_by_team`` maps team_id to its league's
    LeagueInspectionProfile (or None — those pairs report "missing").
    Semantics per pair match the single helper: only fielded robots
    (number <= robots_per_team) count, every fielded robot needs a
    record, and any non-OK result means "failed".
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
    # (robot, date) is unique, so one row per key at most.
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
        # Fewer rows than the profile fields is also "missing": Robot rows
        # are minted lazily (dashboard ensure_robots / robot-page visits),
        # so after a Host raises robots_per_team mid-tournament a team's
        # not-yet-minted robot must flag the team exactly like an existing
        # uninspected one — otherwise the results grid keeps reporting a
        # stale "ok" until someone happens to open the dashboard.
        if profile is None or len(fielded) < profile.robots_per_team:
            statuses[(team_id, date)] = "missing"
            continue
        day_results = [results.get((rid, date)) for rid in fielded]
        if any(r is None for r in day_results):
            statuses[(team_id, date)] = "missing"
        elif any(r not in Inspection.OK_RESULTS for r in day_results):
            statuses[(team_id, date)] = "failed"
        else:
            statuses[(team_id, date)] = "ok"
    return statuses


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
    profile = getattr(team.league, "inspection_profile", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_notes(team, date) -> list:
    """Inspection note text for a team's fielded robots on ``date``.

    Returns a list of ``{"robot": <number>, "note": <text>}`` dicts, one per
    fielded robot (``number <= robots_per_team``) whose inspection record for
    ``date`` carries a non-empty ``notes`` field, ordered by robot number.
    Surplus robots left behind by lowering the profile are excluded, matching
    :func:`team_inspection_status`. A team whose league has no
    LeagueInspectionProfile returns ``[]`` — there is nothing to inspect.

    Derived from :func:`team_inspection_robots`: robots without a record for
    ``date`` carry an empty note there, so filtering on non-empty notes keeps
    exactly the recorded, noted robots.
    """
    return [
        {"robot": r["robot"], "note": r["note"]}
        for r in team_inspection_robots(team, date)
        if r["note"]
    ]


def team_inspection_robots(team, date) -> list:
    """Per-robot inspection status + note for ``team`` on ``date``.

    Returns one ``{"robot": <number>, "status": ..., "note": ...}`` dict per
    fielded robot number ``1..robots_per_team``, ordered by number:

      status "ok"      — the robot has a PASS/CONDITIONAL record on ``date``
      status "failed"  — the robot has a FAIL record on ``date``
      status "missing" — the robot has no record on ``date`` (or no Robot row yet)

    ``note`` is the robot's ``Inspection.notes`` for ``date`` (``""`` when none).
    A team whose league has no LeagueInspectionProfile returns ``[]`` — there is
    nothing to inspect. Surplus robots (number > robots_per_team) are excluded,
    matching :func:`team_inspection_status`.
    """
    from soccer.models import Inspection

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return []
    # (robot, inspection_date) is unique, so at most one record per robot number.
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
        record = records.get(number)
        if record is None:
            robots.append({"robot": number, "status": "missing", "note": ""})
            continue
        result, notes = record
        status = "ok" if result in Inspection.OK_RESULTS else "failed"
        robots.append({"robot": number, "status": status, "note": notes or ""})
    return robots
