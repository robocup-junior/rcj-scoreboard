"""HTML class-based views for Venue + VenueAvailability CRUD (#13).

Read views use ``PublicOrMemberMixin`` so editors and anonymous
viewers of public tournaments can see which venues exist. All
mutating views use ``HostRequiredMixin`` — per Phase 1 policy (see
memory: feedback_editor_role_phase1.md), editors are scorekeeper-only
and cannot manage venues.

Every view composes ``_LeagueScopedMixin`` (from #11) to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg. Venue-scoped
views additionally compose ``_VenueScopedMixin`` (below) to resolve
``self.get_venue()`` from the ``<pk>`` kwarg, scoped through
``league.venues`` so universal (empty-M2M) and multi-league venues
are invisible here — they live in admin.
"""

from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView

from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import Venue
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class _VenueScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_venue()`` resolving the venue from ``<pk>``.

    Scopes through ``self.get_league().venues`` (reverse M2M from
    League) so a venue whose ``leagues`` M2M does not include the URL
    league 404s — universal and multi-league venues live in admin.

    Does NOT override dispatch: keeps the mixin safe to drop into any
    order in the bases list, matching ``_LeagueScopedMixin``'s
    contract.
    """

    venue_url_kwarg = "pk"

    def get_venue(self) -> Venue:
        if not hasattr(self, "_venue_cache"):
            self._venue_cache = get_object_or_404(
                self.get_league().venues,
                pk=self.kwargs[self.venue_url_kwarg],
            )
        return self._venue_cache


class VenueListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Per-league venue list. Host-only chrome gated on ``can_edit``."""

    template_name = "venue/list.html"
    context_object_name = "venues"

    def get_queryset(self):
        return self.get_league().venues.prefetch_related("availability")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class VenueDetailView(PublicOrMemberMixin, _VenueScopedMixin, TemplateView):
    """Venue metadata + its availability list. Host-only add/edit/
    delete chrome is template-gated on ``can_edit``."""

    template_name = "venue/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        venue = self.get_venue()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = venue
        ctx["availability"] = venue.availability.order_by("date", "starts_at")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


# --- Stub views filled in by Tasks 5-9 ------------------------------------
# These placeholders exist so tournament_urls.py can wire up routes now;
# later tasks replace each stub with its real implementation.


class VenueCreateView(HostRequiredMixin, _LeagueScopedMixin, TemplateView):
    template_name = "venue/form.html"  # overridden in Task 5


class VenueUpdateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/form.html"  # overridden in Task 5


class VenueDeleteView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/delete.html"  # overridden in Task 6


class AvailabilityCreateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_form.html"  # overridden in Task 7


class AvailabilityUpdateView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_form.html"  # overridden in Task 8


class AvailabilityDeleteView(HostRequiredMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/availability_delete.html"  # overridden in Task 9
