"""The site checklist library as a file: the templates that ship with the app.

A template is matched by (sport, name) among the site rows (``tournament`` empty). A match is
updated in place: bundled items overwrite the item with the same key, missing ones are added, and
items an admin added themselves stay. Tournament copies are never touched.
"""

import json
from pathlib import Path

from django.db import transaction

from inspection.models import ChecklistItem, ChecklistTemplate

BUNDLED = Path(__file__).with_name("rcj-templates.json")

ITEM_FIELDS = (
    "label",
    "kind",
    "unit",
    "limit",
    "expected",
    "rule",
    "measured_allowance",
    "choices",
    "passing",
)


def bundled() -> list[dict]:
    return json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"]


@transaction.atomic
def import_bundled() -> tuple[int, int]:
    """Create or update the site rows from the bundled file; ``(added, updated)``. ``updated``
    counts rows that existed and really changed, so running it again returns ``(0, 0)``."""
    added = updated = 0
    for entry in bundled():
        row = ChecklistTemplate.objects.filter(
            tournament__isnull=True, sport=entry["sport"], name=entry["name"], archived=False
        ).first()
        changed_row, is_new = False, row is None
        if row is None:
            row = ChecklistTemplate.objects.create(
                sport=entry["sport"],
                name=entry["name"],
                template_key=entry["template_key"],
                requires_robot_photo=entry["requires_robot_photo"],
            )
            added += 1
        elif (row.template_key, row.requires_robot_photo) != (
            entry["template_key"],
            entry["requires_robot_photo"],
        ):
            row.template_key = entry["template_key"]
            row.requires_robot_photo = entry["requires_robot_photo"]
            row.save(update_fields=["template_key", "requires_robot_photo"])
            changed_row = True
        existing = {item.key: item for item in row.items.all()}
        for position, data in enumerate(entry["items"]):
            fields = {name: data[name] for name in ITEM_FIELDS}
            item = existing.get(data["key"])
            if item is None:
                ChecklistItem.objects.create(
                    checklist=row, key=data["key"], position=position, **fields
                )
                changed_row = True
                continue
            changed = {
                name: value for name, value in fields.items() if getattr(item, name) != value
            }
            if item.position != position:
                changed["position"] = position
            if changed:
                for name, value in changed.items():
                    setattr(item, name, value)
                item.save()
                changed_row = True
        if changed_row and not is_new:
            updated += 1
    return added, updated
