"""The site checklist library as a file: the templates that ship with the app.

A template is matched by (sport, name) among the site rows (``tournament`` empty). A match is
updated in place: bundled items overwrite the item with the same key, missing ones are added, and
items an admin added themselves stay. Tournament copies are never touched.
"""

import json
from pathlib import Path

from django.db import transaction
from django.db.models import Max

from inspection.models import ITEM_FIELDS as MODEL_ITEM_FIELDS
from inspection.models import ChecklistItem, ChecklistTemplate

BUNDLED = Path(__file__).with_name("rcj-templates.json")

#: What the bundled file sets of an item (its key and position come from the file's order).
ITEM_FIELDS = tuple(
    field for field in MODEL_ITEM_FIELDS if field not in ("key", "position", "active")
)

#: The checklist-level columns the bundled file sets (besides name and sport).
ROW_FIELDS = ("template_key", "team_photo", "photo_slots")


def bundled() -> list[dict]:
    return json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"]


def _create_row(entry: dict) -> ChecklistTemplate:
    return ChecklistTemplate.objects.create(
        sport=entry["sport"], name=entry["name"], **{name: entry[name] for name in ROW_FIELDS}
    )


def _add_items(row: ChecklistTemplate, entry: dict, start: int = 0) -> None:
    for position, data in enumerate(entry["items"], start):
        ChecklistItem.objects.create(
            checklist=row,
            key=data["key"],
            position=position,
            **{name: data[name] for name in ITEM_FIELDS},
        )


def is_bundled(row: ChecklistTemplate) -> bool:
    """Whether ``row`` is a template that ships with the app: the (sport, name) and the rulebook
    category of a bundled entry. A copy renamed to a bundled name keeps another category, or is
    not it."""
    return any(
        t["sport"] == row.sport and t["name"] == row.name and t["template_key"] == row.template_key
        for t in bundled()
    )


@transaction.atomic
def load_missing(template_key: str) -> int:
    """Make the bundled templates of the rulebook category ``template_key`` present, touching
    nothing that is there: a bundled template with no site row is created; a site row with its
    (sport, name) and no category (hand-made before the bundle was loaded; the name is unique) is
    given the category and the bundled items it lacks, its own items and settings kept. A row of
    another category is left alone. Returns how many rows were created or taken over."""
    made = 0
    for entry in bundled():
        if entry["template_key"] != template_key:
            continue
        row = ChecklistTemplate.objects.filter(
            tournament__isnull=True, sport=entry["sport"], name=entry["name"], archived=False
        ).first()
        if row is None:
            _add_items(_create_row(entry), entry)
        elif row.template_key == "":
            row.template_key = template_key
            row.save(update_fields=["template_key"])
            have = set(row.items.values_list("key", flat=True))
            last = row.items.aggregate(last=Max("position"))["last"]
            lacking = {"items": [i for i in entry["items"] if i["key"] not in have]}
            _add_items(row, lacking, 0 if last is None else last + 1)
        else:
            continue
        made += 1
    return made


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
            row = _create_row(entry)
            added += 1
        else:
            wanted = {name: entry[name] for name in ROW_FIELDS}
            changed = [name for name, value in wanted.items() if getattr(row, name) != value]
            if changed:
                for name in changed:
                    setattr(row, name, wanted[name])
                row.save(update_fields=changed)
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
