"""Tournament copies of the site checklist library.

A copy is a starting point: it gets the library row's items once, keeps ``source`` pointing at
the row, and editing either side never touches the other. "Update from the library"
(``update_from_library``) is the way back. Inspections already recorded keep the frozen
``ChecklistVersion`` they were made against.
"""

from django.db import transaction

from inspection.checklists import ITEM_COPY_FIELDS, copy_name
from inspection.models import ChecklistItem, ChecklistTemplate


def library_rows():
    """The site rows, in list order."""
    return ChecklistTemplate.objects.filter(tournament__isnull=True, archived=False).order_by(
        "sport", "name"
    )


@transaction.atomic
def copy_one(site, tournament, name: str) -> ChecklistTemplate:
    """A copy of the library row ``site`` in ``tournament`` called ``name`` (the caller made sure
    it is free), linked to its source."""
    copy = ChecklistTemplate.objects.create(
        tournament=tournament,
        source=site,
        name=name,
        sport=site.sport,
        template_key=site.template_key,
        requires_robot_photo=site.requires_robot_photo,
    )
    # One row at a time, so each item reaches the audit log.
    for item in site.items.all():
        ChecklistItem.objects.create(
            checklist=copy, **{field: getattr(item, field) for field in ITEM_COPY_FIELDS}
        )
    return copy


@transaction.atomic
def copy_to_tournament(site_rows, tournament) -> list[ChecklistTemplate]:
    """An editable copy of each of ``site_rows`` in ``tournament``, linked to its source. A name
    the tournament already has gets " (copy)" added (numbered when that is taken too)."""
    copies = []
    for site in site_rows:
        taken = ChecklistTemplate.objects.filter(
            tournament=tournament, name__iexact=site.name, archived=False
        ).exists()
        name = copy_name(tournament, site) if taken else site.name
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
    copy.requires_robot_photo = site.requires_robot_photo
    copy.template_key = site.template_key
    copy.save(update_fields=["requires_robot_photo", "template_key"])
    existing = {item.key: item for item in copy.items.all()}
    wanted = set()
    for source_item in site.items.all():
        wanted.add(source_item.key)
        fields = {name: getattr(source_item, name) for name in ITEM_COPY_FIELDS}
        item = existing.get(source_item.key)
        if item is None:
            ChecklistItem.objects.create(checklist=copy, **fields)
            continue
        changed = [name for name, value in fields.items() if getattr(item, name) != value]
        for name in changed:
            setattr(item, name, fields[name])
        if changed:
            item.save()
    for key, item in existing.items():
        if key not in wanted:
            item.delete()
