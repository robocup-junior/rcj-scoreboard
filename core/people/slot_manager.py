"""Tournaments whose volunteers apply in the slot manager (``Tournament.people_source``).

Phase 1 only points there: ``settings.SLOT_MANAGER_URL`` (empty until the slot manager is
online) is the link, and no slot manager API is called. Such a tournament serves no join links:
the pages that manage them and the codes that open them answer with a notice (Ruling BA), and the
links themselves are never changed, so switching back to "Entered here" makes them work again.
"""

from django.conf import settings
from django.shortcuts import render
from django.utils.translation import gettext as _

from core.people.applications import AWAITING


def slot_manager_url() -> str:
    return settings.SLOT_MANAGER_URL


def slot_manager_notice(request, tournament, *, title, text, status=200):
    """The short page that points a tournament's people to the slot manager."""
    return render(
        request,
        "people/slot_manager_notice.html",
        {
            "tournament": tournament,
            "slot_manager_url": slot_manager_url(),
            "notice_title": title,
            "notice_text": text,
        },
        status=status,
    )


class SlotManagerNoticeMixin:
    """For the Volunteer applications pages: a tournament whose volunteers apply in the slot
    manager answers with a short notice instead, once no application from before waits
    (Ruling AV: those stay decidable here). Place it after the access mixin, so the caller's
    access is checked first."""

    def dispatch(self, request, *args, **kwargs):
        tournament = self.tournament
        if tournament.uses_slot_manager and not tournament.people.filter(AWAITING).exists():
            return slot_manager_notice(
                request,
                tournament,
                title=_("Volunteer applications"),
                text=_("%(tournament)s takes volunteer applications in the slot manager, not here.")
                % {"tournament": tournament.name},
            )
        return super().dispatch(request, *args, **kwargs)


class NoJoinLinksMixin:
    """For the join link pages and their POSTs: a tournament whose people come from the slot
    manager serves no join links, so every method answers with a notice and changes nothing.
    Place it after the access mixin, so the caller's access is checked first."""

    def dispatch(self, request, *args, **kwargs):
        tournament = self.tournament
        if tournament.uses_slot_manager:
            return slot_manager_notice(
                request,
                tournament,
                title=_("Join links"),
                text=_(
                    "%(tournament)s gets its people from the slot manager: it has no join "
                    "links here, and none works."
                )
                % {"tournament": tournament.name},
            )
        return super().dispatch(request, *args, **kwargs)
