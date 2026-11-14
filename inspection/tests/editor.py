"""The POST the checklist editor sends: every row as the page shows it, with the changes asked."""


def editor_data(checklist, *, name=None, edits=None, add=(), remove=(), order=None):
    """Form data for ``ChecklistEditor``.

    ``edits`` maps an item key to the fields to change (label, rule, limit, unit, active);
    ``add`` lists new rows (label, kind, rule, limit, unit); ``remove`` lists item keys to
    delete; ``order`` lists item keys in the order wanted (default: as stored)."""
    edits = edits or {}
    items = list(checklist.items.order_by("position", "pk"))
    wanted = list(order) if order else [item.key for item in items]
    data = {"name": checklist.name if name is None else name}
    for index, item in enumerate(items):
        fields = {
            "label": item.label,
            "rule": item.rule,
            "limit": "" if item.limit is None else f"{item.limit:g}",
            "unit": item.unit,
            "active": item.active,
            **edits.get(item.key, {}),
        }
        prefix = f"items-{index}-"
        data[prefix + "pk"] = item.pk
        data[prefix + "position"] = wanted.index(item.key) if item.key in wanted else index
        for field in ("label", "rule", "limit", "unit"):
            data[prefix + field] = fields[field]
        if fields["active"]:
            data[prefix + "active"] = "on"
        if item.key in remove:
            data[prefix + "DELETE"] = "on"
    for offset, row in enumerate(add):
        prefix = f"items-{len(items) + offset}-"
        data[prefix + "pk"] = ""
        data[prefix + "position"] = len(items) + offset
        data[prefix + "kind"] = row.get("kind", "bool")
        for field in ("label", "rule", "limit", "unit"):
            data[prefix + field] = row.get(field, "")
        data[prefix + "active"] = "on"
    data.update(
        {
            "items-TOTAL_FORMS": len(items) + len(add),
            "items-INITIAL_FORMS": len(items),
            "items-MIN_NUM_FORMS": 0,
            "items-MAX_NUM_FORMS": 1000,
        }
    )
    return data
