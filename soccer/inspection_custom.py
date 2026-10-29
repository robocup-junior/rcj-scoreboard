"""Host-added checklist items (#379): which ones apply, and how they join the checklist."""

from django.db.models import Q

from soccer.inspection_criteria import BOOL, Criterion, template_for
from soccer.models import InspectionCustomItem

RULE_TEXT = "Added by the hosts"


def custom_items_for(league, category, *, include_inactive=False):
    """The host-added items of ``league``'s checklist, in display order."""
    items = InspectionCustomItem.objects.filter(
        Q(league__isnull=True) | Q(league=league),
        Q(category="") | Q(category=category),
        tournament_id=league.tournament_id,
    )
    if not include_inactive:
        items = items.filter(active=True)
    return list(items.order_by("position", "pk"))


def criterion_for(item) -> Criterion:
    """A check as a yes/no criterion, keyed ``custom_<pk>`` like its recorded answers."""
    return Criterion(item.key, item.label, BOOL, rule=RULE_TEXT)


def checklist_for(league, category, *, recorded_keys=()):
    """``(criteria, notices)``: the standard criteria, then the hosts' checks and notices.

    Inactive checks stay listed when they have a recorded answer (``recorded_keys``), so
    history keeps showing what was asked.
    """
    items = custom_items_for(league, category, include_inactive=bool(recorded_keys))
    checks = [
        criterion_for(item)
        for item in items
        if item.is_check and (item.active or item.key in recorded_keys)
    ]
    notices = [item for item in items if not item.is_check and item.active]
    return (*template_for(category), *checks), notices
