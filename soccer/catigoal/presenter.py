"""Turn a Plan into template context for the web import preview."""

import datetime
import zoneinfo

from .plan import SUMMARY_ROWS

# Feed rows that cannot be imported whatever the host decides. Every other
# kind is "needs resolution", so a new warning kind is surfaced, not hidden.
_CANNOT_KINDS = {"placeholder_dropped", "unknown_stage", "score_not_imported", "event_no_time"}

_KIND_LABELS = {
    "timezone_missing": "Timezone required (CatiGoal published none)",
    "timezone_mismatch": "Selected timezone differs from CatiGoal",
    "country_unresolved": "Country could not be resolved from CatiGoal",
    "already_scored": "Already scored on CatiGoal (imported as fixtures to play here)",
    "placeholder_dropped": "Dropped — fixtures with no teams assigned yet",
    "unknown_stage": "Skipped — stage type could not be recognized",
    "score_not_imported": "Score not imported (tied knockout)",
    "event_no_time": "Skipped — an interview entry with no start time",
    "event_team_unmatched": "Interview imported without its team (no single team of that name)",
    "field_not_usable": "Field not open to the match's league (imported without a field)",
}


def _grouped(warnings_by_kind, cannot):
    return [
        {"kind": kind, "label": _KIND_LABELS.get(kind, kind), "messages": messages}
        for kind, messages in warnings_by_kind.items()
        if (kind in _CANNOT_KINDS) == cannot
    ]


def _utc_offset_label(tz_name, ref_date):
    """'UTC-3' style label at the tournament start ('' for an unknown zone).

    CatiGoal publishes POSIX zones like ``Etc/GMT+3`` (= UTC-3), which read backwards.
    """
    if not tz_name:
        return ""
    try:
        zone = zoneinfo.ZoneInfo(tz_name)
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        return ""
    ref = datetime.datetime.combine(
        ref_date or datetime.date(2025, 1, 1), datetime.time(12, 0), tzinfo=zone
    )
    total = int(ref.utcoffset().total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, minutes = divmod(abs(total) // 60, 60)
    return f"UTC{sign}{hours}" + (f":{minutes:02d}" if minutes else "")


def plan_to_context(plan):
    warnings_by_kind = {}
    for w in plan.warnings:
        warnings_by_kind.setdefault(w.kind, []).append(w.message)
    needs_resolution = _grouped(warnings_by_kind, cannot=False)
    cannot_import = _grouped(warnings_by_kind, cannot=True)
    summary = plan.summary()
    t = plan.tournament
    timezone = t.timezone if t else ""
    return {
        "summary": summary,
        "summary_rows": [(name.title(), summary[name]) for name in SUMMARY_ROWS],
        "tournament_name": t.name if t else "",
        "tournament_action": t.action.value if t else "",
        "timezone": timezone,
        "timezone_offset": _utc_offset_label(timezone, plan.tournament_start_date),
        "start_date": plan.tournament_start_date,
        "end_date": plan.tournament_end_date,
        "event_count": summary["events"]["create"] + summary["events"]["update"],
        "scored_count": sum(1 for m in plan.matches if m.status == "completed" and not m.is_bye),
        "warning_sections": [
            ("warning", "Needs your attention before importing", needs_resolution),
            ("secondary", "Cannot be imported (left out)", cannot_import),
        ],
    }
