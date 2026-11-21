"""Tournaments whose volunteers apply in the slot manager (``Tournament.people_source``).

Phase 1 only points there: ``settings.SLOT_MANAGER_URL`` (empty until the slot manager is
online) is the link, and no slot manager API is called.
"""

from django.conf import settings
from django.shortcuts import render


def slot_manager_url() -> str:
    return settings.SLOT_MANAGER_URL


class SlotManagerNoticeMixin:
    """For the Volunteer applications pages: a tournament whose volunteers apply in the slot
    manager answers with a short notice instead. Place it after the access mixin, so the
    caller's access is checked first."""

    def dispatch(self, request, *args, **kwargs):
        if self.tournament.uses_slot_manager:
            return render(
                request,
                "people/slot_manager_notice.html",
                {"tournament": self.tournament, "slot_manager_url": slot_manager_url()},
            )
        return super().dispatch(request, *args, **kwargs)
