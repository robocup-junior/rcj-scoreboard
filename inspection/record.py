"""A recorded inspection read back: its answers against the checklist version it was recorded
with, and the comparison with a checklist as it is today (definitions only; reading history never
mints a version or evaluates anything)."""

from django.db.models import Q

from inspection.checklists import rulebook_criteria
from inspection.criteria import BATTERY, CHOICE, describe_battery
from inspection.models import ChecklistTemplate
from inspection.points import checklist_uses, compare_choice_label


def _crit_rows(inspection, criteria):
    results = {r.criterion_key: r for r in inspection.results.all()}
    return [
        {
            "crit": crit,
            "result": results.get(crit.key),
            "choice_label": dict(crit.choices).get(results[crit.key].value_choice, "")
            if crit.kind == CHOICE and crit.key in results
            else "",
            "how": describe_battery(results[crit.key].inputs, results[crit.key].value_number)
            if crit.kind == BATTERY and crit.key in results
            else "",
        }
        for crit in criteria
    ]


def compare_choices(tournament, inspection):
    """The checklists the comparison offers: the tournament's (as the Setup tab offers them), plus
    the record's own if it was deleted since, each with its label."""
    if not inspection.checklist_version_id:
        return []
    own = inspection.checklist_version.checklist_id
    choices = list(
        ChecklistTemplate.objects.filter(Q(archived=False) | Q(pk=own), tournament=tournament)
    )
    uses = checklist_uses(tournament)
    for checklist in choices:
        checklist.compare_label = compare_choice_label(checklist, uses)
    return choices


def _compare(entry, version, choices, query):
    """Fill ``entry`` with the comparison against the record's own checklist, or the one
    ``?checklist=`` chooses when ``?compare=`` opens this record's comparison."""
    own = version.checklist
    entry["compare_open"] = query.get("compare") == str(entry["inspection"].pk)
    chosen = query.get("checklist") if entry["compare_open"] else None
    checklist = next((c for c in choices if str(c.pk) == chosen), own)
    entry["compare_checklist"] = checklist
    entry["compare_foreign"] = checklist.pk != own.pk
    current = checklist.content()
    latest = checklist.versions.order_by("-number").first()
    number = latest.number if latest else 0
    if latest is None or latest.content_hash != checklist.content_hash():
        number += 1
    entry["current_number"] = number
    rows = {row["crit"].key: row for row in entry["crit_rows"]}
    old = {item["key"]: item for item in version.items if item["active"] or item["key"] in rows}
    new = {item["key"]: item for item in current if item["active"]}
    for key in dict.fromkeys([*old, *new]):
        before, after = old.get(key), new.get(key)
        row = rows.get(key)
        if row is None:
            row = {"crit": before or after, "not_recorded": before is None}
            entry["crit_rows"].append(row)
            row["comparison_only"] = True
        if after is None:
            changes = [f"removed in v{number}"]
        elif before is None:
            changes = [f"added in v{number}", after["label"]]
            if after["limit"] is not None:
                changes.append(f"limit {after['limit']}")
        else:
            changes = []
            for field in before:
                if field in {"key", "position", "active"} or before[field] == after[field]:
                    continue
                if field == "label":
                    changes.append(f'renamed: "{after[field]}"')
                else:
                    changes.append(f"{field} {before[field]} → {after[field]}")
        row["comparison"] = ", ".join(changes) or "unchanged"


def record_entry(inspection, tournament, category, query):
    """What the record page shows of ``inspection``: its answer rows, the notices it carried and
    the comparison state (``query`` is the request's GET)."""
    entry = {"inspection": inspection, "version": None, "notices": []}
    version = inspection.checklist_version
    if version is None:  # no pinned version (the column is nullable): the rulebook template
        entry["crit_rows"] = _crit_rows(inspection, rulebook_criteria(category))
        return entry, []
    recorded = {r.criterion_key for r in inspection.results.all()}
    entry["version"] = version
    # An item switched off since still shows its recorded answer.
    entry["crit_rows"] = _crit_rows(inspection, version.criteria(include=recorded))
    entry["notices"] = [row for row in version.items if row["kind"] == "notice" and row["active"]]
    choices = compare_choices(tournament, inspection)
    _compare(entry, version, choices, query)
    return entry, choices
