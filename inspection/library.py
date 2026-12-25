"""The checklist library: the site's rows, the tournaments' copies of them and the templates that
ship with the app. Inspections already recorded keep the frozen ``ChecklistVersion`` they were made
against, whatever happens to the checklist.

A bundled template is matched by (sport, name) among the site rows. A match is updated in place:
bundled items overwrite the item with the same key, missing ones are added, and items an admin added
themselves stay. Tournament copies are never touched.
"""

import json
from pathlib import Path

from django.db import transaction
from django.db.models import Max

from core.library import Library
from inspection.models import ITEM_FIELDS as MODEL_ITEM_FIELDS
from inspection.models import ChecklistItem, ChecklistTemplate

BUNDLED = Path(__file__).with_name("library") / "rcj-templates.json"

#: What the bundled file sets of an item (its key and position come from the file's order), with
#: its "pending review" mark (not checklist content, so not in the model's ITEM_FIELDS).
ITEM_FIELDS = (
    *(field for field in MODEL_ITEM_FIELDS if field not in ("key", "position", "active")),
    "pending_review",
)

#: The checklist-level columns the bundled file sets (besides name and sport).
ROW_FIELDS = ("template_key", "team_photo", "photo_slots")


def bundled() -> list[dict]:
    return json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"]


def _put_items(checklist: ChecklistTemplate, items, *, drop=False) -> bool:
    """Add or change the items of ``checklist`` to ``items`` (their columns, matched by key); with
    ``drop`` the others go. Returns whether anything changed. One row at a time, so each reaches the
    audit log."""
    existing = {item.key: item for item in checklist.items.all()}
    changed = False
    for fields in items:
        item = existing.pop(fields["key"], None) or ChecklistItem(checklist=checklist)
        if item.pk and all(getattr(item, name) == value for name, value in fields.items()):
            continue
        for name, value in fields.items():
            setattr(item, name, value)
        item.save()
        changed = True
    if drop:
        for item in existing.values():
            item.delete()
            changed = True
    return changed


def _bundled_items(entry: dict) -> list[dict]:
    return [
        {"key": data["key"], "position": position, **{name: data[name] for name in ITEM_FIELDS}}
        for position, data in enumerate(entry["items"])
    ]


class ChecklistLibrary(Library):
    model = ChecklistTemplate
    fields = ("sport", *ROW_FIELDS)
    live = {"archived": False}

    def rows(self, owner=None):
        # Said here: a query with a count drops the model's own ordering.
        return super().rows(owner).order_by("sport", "name")

    def beside(self, row, owner):
        rows = self.rows(owner)
        return rows if owner else rows.filter(sport=row.sport)

    def take(self, copy, row, **own):
        super().take(copy, row, **own)
        items = [
            {**item.as_dict(), "pending_review": item.pending_review} for item in row.items.all()
        ]
        _put_items(copy, items, drop=True)

    def duplicate(self, row):
        """The new row has no rulebook category, so it never becomes what a category resolves to."""
        return super().duplicate(row, template_key="")


LIBRARY = ChecklistLibrary()


def _bundled_row(entry: dict) -> ChecklistTemplate | None:
    return LIBRARY.rows().filter(sport=entry["sport"], name=entry["name"]).first()


def _create_row(entry: dict) -> None:
    row = ChecklistTemplate.objects.create(
        sport=entry["sport"], name=entry["name"], **{name: entry[name] for name in ROW_FIELDS}
    )
    _put_items(row, _bundled_items(entry))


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
        row = _bundled_row(entry)
        if row is None:
            _create_row(entry)
        elif row.template_key == "":
            row.template_key = template_key
            row.save(update_fields=["template_key"])
            have = set(row.items.values_list("key", flat=True))
            last = row.items.aggregate(last=Max("position"))["last"]
            lacking = [item for item in _bundled_items(entry) if item["key"] not in have]
            for position, item in enumerate(lacking, 0 if last is None else last + 1):
                item["position"] = position
            _put_items(row, lacking)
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
        row = _bundled_row(entry)
        if row is None:
            _create_row(entry)
            added += 1
            continue
        changed = [name for name in ROW_FIELDS if getattr(row, name) != entry[name]]
        if changed:
            for name in changed:
                setattr(row, name, entry[name])
            row.save(update_fields=changed)
        if _put_items(row, _bundled_items(entry)) or changed:
            updated += 1
    return added, updated
