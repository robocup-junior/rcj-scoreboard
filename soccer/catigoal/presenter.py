"""Turn a Plan into template context for the web import preview."""

import datetime
import zoneinfo

from soccer.catigoal.plan import SUMMARY_ROWS, Action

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


_MAX_NAMED = 6


def replace_confirm_text(plan):
    """What a confirmed import overwrites and with what, for the in-page confirmation. Only
    matches (and calendar items, which the page counts by themselves) are ever updated."""
    names = [f"{m.league_abbrev} {m.sequence}" for m in plan.matches if m.action == Action.UPDATE]
    replaces = "nothing that already exists here"
    if names:
        more = len(names) - _MAX_NAMED
        shown = ", ".join(names[:_MAX_NAMED]) + (f" and {more} more" if more > 0 else "")
        noun = "match" if len(names) == 1 else "matches"
        replaces = f"{len(names)} {noun} ({shown}). Their current values here are overwritten"
    summary = plan.summary()
    created = sum(summary[name]["create"] for name in SUMMARY_ROWS if name != "events")
    by = "what CatiGoal publishes now" + (
        f", and {created} new row{'s' if created != 1 else ''} added" if created else ""
    )
    return {"replaces": replaces, "by": by}


def plan_to_context(plan):
    warnings_by_kind = {}
    for w in plan.warnings:
        warnings_by_kind.setdefault(w.kind, []).append(w.message)
    needs_resolution = _grouped(warnings_by_kind, cannot=False)
    cannot_import = _grouped(warnings_by_kind, cannot=True)
    summary = plan.summary()
    t = plan.tournament
    return {
        "summary": summary,
        "summary_rows": [(name.title(), summary[name]) for name in SUMMARY_ROWS],
        "tournament_name": t.name,
        "tournament_action": t.action.value,
        "timezone": t.timezone,
        "timezone_offset": _utc_offset_label(t.timezone, plan.tournament_start_date),
        "start_date": plan.tournament_start_date,
        "end_date": plan.tournament_end_date,
        "event_count": summary["events"]["create"] + summary["events"]["update"],
        "replace_confirm": replace_confirm_text(plan),
        "scored_count": sum(1 for m in plan.matches if m.status == "completed" and not m.is_bye),
        "warning_sections": [
            ("warning", "Needs your attention before importing", needs_resolution),
            ("secondary", "Cannot be imported (left out)", cannot_import),
        ],
    }
