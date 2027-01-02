"""Turn a Plan into template context for the web import preview."""

import datetime
import zoneinfo

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, ngettext_lazy, pgettext_lazy

from soccer.catigoal.plan import SUMMARY_ROWS

# Feed rows that cannot be imported whatever the host decides. Every other
# kind is "needs resolution", so a new warning kind is surfaced, not hidden.
_CANNOT_KINDS = {"placeholder_dropped", "unknown_stage", "score_not_imported", "event_no_time"}

_KIND_LABELS = {
    "timezone_missing": gettext_lazy("Timezone required (CatiGoal published none)"),
    "timezone_mismatch": gettext_lazy("Selected timezone differs from CatiGoal"),
    "country_unresolved": gettext_lazy("Country could not be resolved from CatiGoal"),
    "already_scored": gettext_lazy(
        "Already scored on CatiGoal (imported as fixtures to play here)"
    ),
    "placeholder_dropped": gettext_lazy("Dropped — fixtures with no teams assigned yet"),
    "unknown_stage": gettext_lazy("Skipped — stage type could not be recognized"),
    "score_not_imported": gettext_lazy("Score not imported (tied knockout)"),
    "event_no_time": gettext_lazy("Skipped — an interview entry with no start time"),
    "event_team_unmatched": gettext_lazy(
        "Interview imported without its team (no single team of that name)"
    ),
    "field_not_usable": gettext_lazy(
        "Field not open to the match's league (imported without a field)"
    ),
}

_ROW_LABELS = {
    "leagues": gettext_lazy("Leagues"),
    "stages": gettext_lazy("Stages"),
    "teams": gettext_lazy("Teams"),
    "fields": gettext_lazy("Fields"),
    "matches": gettext_lazy("Matches"),
    "events": gettext_lazy("Calendar items"),
    "referees": pgettext_lazy("table column", "Referees"),
}

# What an import overwrites, by the kind of row: "3 teams (A, B, C)".
_OVERWRITTEN = {
    "leagues": ngettext_lazy("%(n)s league (%(names)s)", "%(n)s leagues (%(names)s)", "n"),
    "stages": ngettext_lazy("%(n)s stage (%(names)s)", "%(n)s stages (%(names)s)", "n"),
    "teams": ngettext_lazy("%(n)s team (%(names)s)", "%(n)s teams (%(names)s)", "n"),
    "fields": ngettext_lazy("%(n)s field (%(names)s)", "%(n)s fields (%(names)s)", "n"),
    "matches": ngettext_lazy("%(n)s match (%(names)s)", "%(n)s matches (%(names)s)", "n"),
    "referees": ngettext_lazy("%(n)s referee (%(names)s)", "%(n)s referees (%(names)s)", "n"),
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


def _named(kind, names):
    """'3 teams (A, B, C and 1 more)'; empty when there are none."""
    if not names:
        return ""
    shown = ", ".join(names[:_MAX_NAMED])
    more = len(names) - _MAX_NAMED
    if more > 0:
        shown = _("%(names)s and %(n)s more") % {"names": shown, "n": more}
    return _OVERWRITTEN[kind] % {"n": len(names), "names": shown}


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
        _("%(rows)s. Their current values here are overwritten") % {"rows": "; ".join(parts)}
        if parts
        else _("nothing that already exists here")
    )
    by = (
        ngettext(
            "what CatiGoal publishes now, and %(n)s new row added",
            "what CatiGoal publishes now, and %(n)s new rows added",
            created,
        )
        % {"n": created}
        if created
        else _("what CatiGoal publishes now")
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
        "summary_rows": [(_ROW_LABELS[name], summary[name]) for name in SUMMARY_ROWS],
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
            ("warning", _("Needs your attention before importing"), needs_resolution),
            ("secondary", _("Cannot be imported (left out)"), cannot_import),
        ],
    }
