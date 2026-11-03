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


def team_inspection_statuses(pairs, profile_by_team) -> dict:
    """Batch ``(team_id, date) -> "ok" | "conditional" | "pregame" | "failed" | "missing"``.

    Thin wrapper over ``soccer.inspection_rules.day_clearances``'s rules for one release:
    the team's status is its worst fielded robot's (no profile: "missing").
    """
    from core.models import Team
    from soccer.inspection_rules import resolve_days

    pairs = set(pairs)
    teams = {t.pk: t for t in Team.objects.filter(pk__in={team_id for team_id, _ in pairs})}
    resolved = resolve_days(
        (team_id, date, teams[team_id], profile_by_team.get(team_id))
        for team_id, date in pairs
        if team_id in teams
    )
    return {key: clearance.status for key, clearance in resolved.items()}


def team_inspection_status(team, date) -> str:
    profile = getattr(team.league, "inspection_profile", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_robots(team, date) -> list:
    """``[{"robot", "status", "note"}, ...]`` for fielded robots 1..N; ``[]`` without a profile."""
    profile = getattr(team.league, "inspection_profile", None)
    return league_inspection_robots([team], profile, date)[team.pk]


def league_inspection_robots(teams, profile, date) -> dict:
    """``{team_id: team_inspection_robots(team, date)}`` for teams sharing ``profile``."""
    from soccer.inspection_rules import day_clearances

    teams = list(teams)
    if profile is None:
        return {team.pk: [] for team in teams}
    return {
        team_id: [{"robot": r.number, "status": r.status, "note": r.note} for r in clearance.robots]
        for team_id, clearance in day_clearances(teams, profile, date).items()
    }


def rollup_status(robots) -> str:
    """The team status for ``team_inspection_robots()`` rows, as ``team_inspection_statuses()``."""
    from soccer.inspection_rules import worst_status

    statuses = {row["status"] for row in robots}
    if not robots or "missing" in statuses:
        return "missing"
    return worst_status(statuses)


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


def confirm_conditions(match, condition_ids, *, user, via) -> int:
    """Mark the match's open conditions in ``condition_ids`` as met; the count newly confirmed.

    Only conditions of this match's two teams (their robots' open Conditionals) can be
    confirmed; other ids are ignored. An inspection whose conditions are now all met is
    cleared. The caller holds ``lock_tournament``, so a concurrent clear or inspection is seen.
    """
    wanted = {int(pk) for pk in condition_ids}
    now = timezone.now()
    confirmed, touched = 0, {}
    from soccer.inspection_rules import Need, match_block

    for block in match_block(match):
        for robot in block.robots:
            if Need.CONDITIONS not in robot.needs:
                continue
            for condition in robot.open_conditions:
                if condition.pk in wanted and not condition.is_met:
                    condition.met_at, condition.met_by = now, user
                    condition.met_match, condition.met_via = match, via
                    condition.save(update_fields=["met_at", "met_by", "met_match", "met_via"])
                    confirmed += 1
                    touched[robot.inspection.pk] = robot.inspection
    for inspection in touched.values():
        clear_if_all_met(inspection, user=user, now=now)
    return confirmed


def clear_open_conditional(inspection, *, user, note) -> None:
    """The committee clears ``inspection`` (an open Conditional), with a required note."""
    inspection.cleared_at = timezone.now()
    inspection.cleared_by = user
    inspection.cleared_how = "committee"
    inspection.clear_note = note
    inspection.save(
        update_fields=["cleared_at", "cleared_by", "cleared_how", "clear_note", "updated_at"]
    )
