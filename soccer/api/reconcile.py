"""Best-effort reconciliation of the comm-module MACs a referee app reports with a result."""

import logging
import re

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Q

from inspection.models import Robot
from inspection.service import robots_per_team
from soccer.models import Module, ResultSubmission
from soccer.modules import MAC_PATTERN, normalize_mac

# Kept on the API view's logger name so existing log filters and alerts still match.
logger = logging.getLogger("soccer.api.views")

MAX_ROWS_PER_SIDE = 32


def side_team(match, side):
    return getattr(match, f"{side}_team") if getattr(match, f"{side}_team_id") else None


def _valid_mac(mac):
    normalized = normalize_mac(mac)
    return normalized if re.fullmatch(MAC_PATTERN, normalized) else None


def _log_skipped_parse(reason, **extra):
    logger.info("actual_modules reconciliation skipped", extra={"reason": reason, **extra})


def _parse_row(row):
    """``(row, None)`` for a well-formed row, else ``(None, extra)`` for the skip log."""
    if not isinstance(row, dict):
        return None, {}
    robot, mac, connected = row.get("robot"), row.get("mac"), row.get("connected")
    if not isinstance(robot, int) or isinstance(robot, bool):
        return None, {}
    if not isinstance(mac, str) or not isinstance(connected, bool):
        return None, {"robot": robot}
    mac = mac.strip()
    # An invalid MAC is kept as-is so reconciliation logs skipped_invalid_mac with context.
    if mac:
        mac = _valid_mac(mac) or mac
    return {"robot": robot, "mac": mac, "connected": connected}, None


def parse_actual_modules(value):
    """``{"home": rows, "away": rows}``; malformed data is logged and skipped, never a 422."""
    parsed = {"home": [], "away": []}
    if not isinstance(value, dict):
        _log_skipped_parse("skipped_malformed_report")
        return parsed
    for side in parsed:
        rows = value.get(side)
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            _log_skipped_parse("skipped_malformed_side", side=side)
            continue
        if len(rows) > MAX_ROWS_PER_SIDE:
            _log_skipped_parse(
                "skipped_too_many_rows",
                side=side,
                row_count=len(rows),
                row_limit=MAX_ROWS_PER_SIDE,
            )
            rows = rows[:MAX_ROWS_PER_SIDE]
        for row in rows:
            clean, skip_extra = _parse_row(row)
            if clean is None:
                _log_skipped_parse("skipped_malformed_row", side=side, **skip_extra)
            else:
                parsed[side].append(clean)
    return parsed


def _has_later_team_submission(team, current_match):
    """Whether the API already took a result for a later match of ``team``."""
    m = "token__match__"
    same_stage = Q(**{f"{m}stage": current_match.stage})
    later_in_order = (
        Q(**{f"{m}stage__order__gt": current_match.stage.order})
        | (same_stage & Q(**{f"{m}sequence__gt": current_match.sequence}))
        | (
            same_stage
            & Q(**{f"{m}sequence": current_match.sequence})
            & Q(**{f"{m}pk__gt": current_match.pk})
        )
    )
    later = later_in_order
    if current_match.scheduled_start is not None:
        later = Q(**{f"{m}scheduled_start__gt": current_match.scheduled_start}) | (
            Q(**{f"{m}scheduled_start__isnull": True}) & later_in_order
        )
    return ResultSubmission.objects.filter(
        (Q(**{f"{m}home_team": team}) | Q(**{f"{m}away_team": team}))
        & ~Q(token__match=current_match)
        & later
    ).exists()


def _reconcile_row(team, profile, row):
    """Apply one reported module row; ``(reason, old_mac)`` for the log line."""
    number = row["robot"]
    if not 1 <= number <= robots_per_team(profile):
        return "skipped_unfielded_robot", None
    robot = Robot.objects.filter(team=team, number=number).first()
    if robot is None:
        return "skipped_missing_robot", None
    if not row["mac"]:
        return "skipped_empty_mac", None
    reported_mac = _valid_mac(row["mac"])
    if reported_mac is None:
        return "skipped_invalid_mac", None
    modules = list(Module.objects.filter(robot=robot).order_by("pk"))
    if not modules:
        return "skipped_no_module", None
    if len(modules) > 1:
        return "skipped_ambiguous_module", None
    module = modules[0]
    old_mac = module.mac_address
    if old_mac == reported_mac:
        return "skipped_unchanged", old_mac
    if (
        Module.objects.filter(tournament=module.tournament, mac_address=reported_mac)
        .exclude(pk=module.pk)
        .exists()
    ):
        return "skipped_duplicate_mac", old_mac
    module.mac_address = reported_mac
    try:
        module.save(update_fields=["mac_address", "updated_at"])
    except IntegrityError, ValidationError:
        return "skipped_save_error", old_mac
    return "applied", old_mac


def _side_skip_reason(match, team):
    if team is None:
        return "skipped_missing_team", None
    if _has_later_team_submission(team, match):
        return "skipped_stale_report", None
    profile = getattr(team.league, "inspection_setup", None)
    return ("skipped_no_profile" if profile is None else None), profile


def reconcile_actual_modules(match, actual_modules):
    for side in ("home", "away"):
        rows = actual_modules.get(side, [])
        if not rows:
            continue
        team = side_team(match, side)
        side_reason, profile = _side_skip_reason(match, team)
        for row in rows:
            reason, old_mac = (
                (side_reason, None) if side_reason else _reconcile_row(team, profile, row)
            )
            logger.info(
                "actual_modules reconciliation %s",
                reason,
                extra={
                    "reason": reason,
                    "match_id": match.pk,
                    "match_code": match.code,
                    "match_number": match.number,
                    "side": side,
                    "team_id": getattr(team, "pk", None),
                    "robot": row["robot"],
                    "old_mac": old_mac,
                    "new_mac": row["mac"],
                    "connected": row["connected"],
                },
            )


def try_reconcile_actual_modules(match, submission, actual_modules):
    """Never fails the already-committed score: any error is logged and swallowed."""
    try:
        reconcile_actual_modules(match, actual_modules)
    except Exception:
        logger.exception(
            "actual_modules reconciliation failed",
            extra={
                "reason": "skipped_reconciliation_exception",
                "match_id": match.pk,
                "match_code": match.code,
                "match_number": match.number,
                "submission_id": submission.pk,
            },
        )
