"""Domain helpers for robot inspection: robot rows, day statuses, conditions."""

import datetime
import zoneinfo

from django.utils import timezone

from core.models import tournament_tz


def robots_per_team(profile) -> int:
    """How many robots a team of the league setup's league fields. Every reader asks here, so
    the number can move (for example to a per-robot setting) without hunting for call sites."""
    return profile.robots_per_team


def mint_robots(teams, profile) -> None:
    """Create any missing Robot rows 1..robots_per_team for ``teams``; one read when none are.

    Each insert still goes through get_or_create so it is audited and a concurrent mint is harmless.
    """
    from inspection.models import Robot

    existing = set(
        Robot.objects.filter(team__in=teams, number__lte=robots_per_team(profile)).values_list(
            "team_id", "number"
        )
    )
    for team in teams:
        for number in range(1, robots_per_team(profile) + 1):
            if (team.pk, number) not in existing:
                Robot.objects.get_or_create(team=team, number=number)


def tournament_today(tournament) -> datetime.date:
    return timezone.now().astimezone(tournament_tz(tournament)).date()


def day_bounds(date: datetime.date, tz: zoneinfo.ZoneInfo) -> tuple:
    """Aware ``[start, end)`` of ``date`` in ``tz``."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    return start, start + datetime.timedelta(days=1)


def team_inspection_statuses(pairs, profile_by_team) -> dict:
    """Batch ``(team_id, date) -> "ok" | "conditional" | "pregame" | "failed" | "missing"``.

    Thin wrapper over ``inspection.rules.day_clearances``'s rules for one release:
    the team's status is its worst fielded robot's (no setup: "missing").
    """
    from core.models import Team
    from inspection.rules import resolve_days

    pairs = set(pairs)
    teams = {t.pk: t for t in Team.objects.filter(pk__in={team_id for team_id, _ in pairs})}
    resolved = resolve_days(
        (team_id, date, teams[team_id], profile_by_team.get(team_id))
        for team_id, date in pairs
        if team_id in teams
    )
    return {key: clearance.status for key, clearance in resolved.items()}


def league_inspection_robots(teams, profile, date) -> dict:
    """``{team_id: [{"robot", "status", "note"}, ...]}`` for teams sharing ``profile``."""
    from inspection.rules import day_clearances

    teams = list(teams)
    if profile is None:
        return {team.pk: [] for team in teams}
    return {
        team_id: [{"robot": r.number, "status": r.status, "note": r.note} for r in clearance.robots]
        for team_id, clearance in day_clearances(teams, profile, date).items()
    }


def rollup_status(robots) -> str:
    """The team status for ``league_inspection_robots()`` rows, as ``team_inspection_statuses()``."""
    from inspection.rules import worst_status

    if not robots:
        return "missing"
    return worst_status(row["status"] for row in robots)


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


def confirm_conditions_of(clearances, condition_ids, occasion, *, user, via) -> int:
    """Mark the open conditions in ``condition_ids`` among ``clearances`` (``TeamClearance``
    rows) as met at ``occasion`` (its key); the count newly confirmed. Other ids are ignored. An
    inspection whose conditions are now all met is cleared. The caller holds
    ``lock_tournament``, so a concurrent clear or inspection is seen.
    """
    from inspection.rules import Need

    wanted = {int(pk) for pk in condition_ids}
    now = timezone.now()
    confirmed, touched = 0, {}
    for clearance in clearances:
        for robot in clearance.robots:
            if Need.CONDITIONS not in robot.needs:
                continue
            for condition in robot.open_conditions:
                if condition.pk in wanted and not condition.is_met:
                    condition.met_at, condition.met_by = now, user
                    condition.met_occasion, condition.met_via = occasion, via
                    condition.save(update_fields=["met_at", "met_by", "met_occasion", "met_via"])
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
