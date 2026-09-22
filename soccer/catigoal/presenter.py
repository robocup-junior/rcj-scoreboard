"""Turn a Plan into template context for the web import preview."""

import datetime
import zoneinfo

# Feed rows that cannot be imported whatever the host decides. Every other
# kind is "needs resolution", so a new warning kind is surfaced, not hidden.
_CANNOT_KINDS = {"placeholder_dropped", "unknown_stage", "score_not_imported"}

_KIND_LABELS = {
    "timezone_missing": "Timezone required (CatiGoal published none)",
    "timezone_mismatch": "Selected timezone differs from CatiGoal",
    "country_unresolved": "Country could not be resolved from CatiGoal",
    "already_scored": "Already scored on CatiGoal (imported as fixtures to play here)",
    "placeholder_dropped": "Dropped — fixtures with no teams assigned yet",
    "unknown_stage": "Skipped — stage type could not be recognized",
    "score_not_imported": "Score not imported (tied knockout)",
}


def _grouped(warnings_by_kind, kinds):
    return [
        {"kind": k, "label": _KIND_LABELS.get(k, k), "messages": msgs}
        for k, msgs in warnings_by_kind.items()
        if k in kinds
    ]


def _utc_offset_label(tz_name, ref_date):
    """'UTC-3' style label, evaluated at the tournament start so DST zones show
    the offset in force during the event. CatiGoal publishes POSIX `Etc/GMT+3`
    (= UTC-3), which is confusing on its own. '' when the zone is unknown."""
    if not tz_name:
        return ""
    try:
        zi = zoneinfo.ZoneInfo(tz_name)
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        return ""
    ref = datetime.datetime.combine(
        ref_date or datetime.date(2025, 1, 1), datetime.time(12, 0), tzinfo=zi
    )
    offset = ref.utcoffset()
    if offset is None:
        return ""
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, minutes = abs(total) // 3600, (abs(total) % 3600) // 60
    return f"UTC{sign}{hours}" + (f":{minutes:02d}" if minutes else "")


def plan_to_context(plan):
    warnings_by_kind = {}
    for w in plan.warnings:
        warnings_by_kind.setdefault(w.kind, []).append(w.message)
    resolution_kinds = set(warnings_by_kind) - _CANNOT_KINDS
    t = plan.tournament
    return {
        "summary": plan.summary(),
        "tournament_name": t.name if t else "",
        "tournament_action": t.action.value if t else "",
        "timezone": t.timezone if t else "",
        "timezone_offset": _utc_offset_label(t.timezone if t else "", plan.tournament_start_date),
        "start_date": plan.tournament_start_date,
        "end_date": plan.tournament_end_date,
        "warning_count": len(plan.warnings),
        "warnings_by_kind": warnings_by_kind,
        "scored_count": sum(1 for m in plan.matches if m.status == "completed" and not m.is_bye),
        "needs_resolution": _grouped(warnings_by_kind, resolution_kinds),
        "cannot_import": _grouped(warnings_by_kind, _CANNOT_KINDS),
    }
