"""Tournament copies of the site checklist library.

A copy is a starting point: it gets the library row's items once, keeps ``source`` pointing at
the row, and editing either side never touches the other. "Update from the library"
(``update_from_library``) is the way back. Inspections already recorded keep the frozen
``ChecklistVersion`` they were made against.
"""

from django.db import transaction

from inspection.checklists import _free_name, copy_checklist, copy_name, copy_row_fields
from inspection.models import ITEM_FIELDS, ChecklistItem, ChecklistTemplate


def library_rows():
    """The site rows, in list order."""
    return ChecklistTemplate.objects.filter(tournament__isnull=True, archived=False).order_by(
        "sport", "name"
    )


def copy_one(site, tournament, name: str) -> ChecklistTemplate:
    """A copy of the library row ``site`` in ``tournament`` called ``name`` (the caller made sure
    it is free), linked to its source."""
    return copy_checklist(site, tournament, name, link=site)


@transaction.atomic
def copy_to_tournament(site_rows, tournament) -> list[ChecklistTemplate]:
    """An editable copy of each of ``site_rows`` in ``tournament``, linked to its source. A name
    the tournament already has gets " (copy)" added (numbered when that is taken too)."""
    copies = []
    for site in site_rows:
        try:
            name = _free_name(tournament, site.name)
        except ValueError:
            name = copy_name(tournament, site)
        copies.append(copy_one(site, tournament, name))
    return copies


@transaction.atomic
def update_from_library(copy: ChecklistTemplate) -> None:
    """Replace the items of the tournament copy with its library row's current items (the name
    stays). Items the library no longer has are removed from the copy; recorded inspections keep
    the version they were made against."""
    site = copy.source
    if site is None:
        raise ValueError("This checklist was not copied from the library.")
    for name, value in copy_row_fields(site).items():
        setattr(copy, name, value)
    copy.save(update_fields=list(copy_row_fields(site)))
    existing = {item.key: item for item in copy.items.all()}
    wanted = set()
    for source_item in site.items.all():
        wanted.add(source_item.key)
        fields = source_item.as_dict()
        item = existing.get(source_item.key)
        if item is None:
            ChecklistItem.objects.create(checklist=copy, **fields)
            continue
        changed = [name for name in ITEM_FIELDS if getattr(item, name) != fields[name]]
        for name in changed:
            setattr(item, name, fields[name])
        if changed:
            item.save()
    for key, item in existing.items():
        if key not in wanted:
            item.delete()
