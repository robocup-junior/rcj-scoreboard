"""Tournament copies of the site checklist library.

A copy is a starting point: it gets the library row's items once, keeps ``source`` pointing at
the row, and editing either side never touches the other.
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
def copy_to_tournament(site_rows, tournament) -> list[ChecklistTemplate]:
    """An editable copy of each of ``site_rows`` in ``tournament``, linked to its source. A name
    the tournament already has gets " (copy)" added (numbered when that is taken too)."""
    copies = []
    for site in site_rows:
        taken = ChecklistTemplate.objects.filter(
            tournament=tournament, name__iexact=site.name, archived=False
        ).exists()
        copy = ChecklistTemplate.objects.create(
            tournament=tournament,
            source=site,
            name=copy_name(tournament, site) if taken else site.name,
            sport=site.sport,
            template_key=site.template_key,
            requires_robot_photo=site.requires_robot_photo,
        )
        # One row at a time, so each item reaches the audit log.
        for item in site.items.all():
            ChecklistItem.objects.create(
                checklist=copy,
                **{name: getattr(item, name) for name in ITEM_COPY_FIELDS},
            )
        copies.append(copy)
    return copies
