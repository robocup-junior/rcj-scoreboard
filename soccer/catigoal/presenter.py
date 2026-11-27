"""Turn a Plan into template context for the web import preview."""

import datetime
import zoneinfo

from soccer.catigoal.plan import SUMMARY_ROWS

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


def _named(label, names):
    """'3 teams (A, B, C and 1 more)'; empty when there are none."""
    if not names:
        return ""
    shown = ", ".join(names[:_MAX_NAMED])
    more = len(names) - _MAX_NAMED
    tail = f" and {more} more" if more > 0 else ""
    noun = label if len(names) != 1 else label.rstrip("s")
    return f"{len(names)} {noun} ({shown}{tail})"


def replace_confirm_text(plan):
    """What a confirmed import overwrites and with what, for the in-page confirmation.

    Rows classified ``update`` are already in the database and take the CatiGoal values;
    ``skip`` rows are unchanged, ``create`` rows are new.
    """
    updated = {
        "leagues": [x.name for x in plan.leagues if x.action == "update"],
        "stages": [f"{x.league_abbrev} {x.name}" for x in plan.stages if x.action == "update"],
        "teams": [x.name for x in plan.teams if x.action == "update"],
        "fields": [x.name for x in plan.fields if x.action == "update"],
        "matches": [
            f"{x.league_abbrev} {x.sequence}" for x in plan.matches if x.action == "update"
        ],
        "referees": [
            f"{x.first_name} {x.last_name}".strip() for x in plan.referees if x.action == "update"
        ],
    }
    parts = [text for text in (_named(k, v) for k, v in updated.items()) if text]
    created = sum(
        1
        for attr in ("leagues", "stages", "teams", "fields", "matches", "referees")
        for x in getattr(plan, attr)
        if x.action == "create"
    )
    replaces = (
        "; ".join(parts) + ". Their current values here are overwritten"
        if parts
        else "nothing that already exists here"
    )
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
        "replace_confirm": replace_confirm_text(plan),
        "scored_count": sum(1 for m in plan.matches if m.status == "completed" and not m.is_bye),
        "warning_sections": [
            ("warning", "Needs your attention before importing", needs_resolution),
            ("secondary", "Cannot be imported (left out)", cannot_import),
        ],
    }
