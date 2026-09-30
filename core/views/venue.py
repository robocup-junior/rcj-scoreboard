"""Venue + VenueAvailability views. Reads are public-or-member; mutations are host-only.

A league's venues are the tournament's venues linked to it or to no league
(universal), mirroring scheduler eligibility. The tournament filter keeps a
corrupt cross-tournament M2M row from leaking a foreign venue.
"""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.venue import VenueAvailabilityForm, VenueForm
from core.mixins import HostRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import Venue
from core.nav import NextUrlMixin, safe_next_url


class _VenueScopedMixin(LeagueScopedMixin):
    def league_venues(self):
        return Venue.objects.filter(
            Q(leagues=self.league) | Q(leagues__isnull=True), tournament_id=self.tournament.pk
        ).distinct()

    @cached_property
    def venue(self) -> Venue:
        return get_object_or_404(self.league_venues(), pk=self.kwargs["pk"])

    def venue_detail_url(self) -> str:
        return self.url("tournament:venue_detail", pk=self.venue.pk)


class VenueListView(NextUrlMixin, PublicOrMemberMixin, _VenueScopedMixin, ListView):
    template_name = "venue/list.html"
    context_object_name = "venues"

    def get_queryset(self):
        return (
            self.league_venues()
            .annotate(availability_count=Count("availability", distinct=True))
            .prefetch_related("leagues")
            # Meta.ordering is dropped from GROUP BY queries.
            .order_by("name", "id")
        )


class VenueDetailView(NextUrlMixin, PublicOrMemberMixin, _VenueScopedMixin, TemplateView):
    template_name = "venue/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["venue"] = self.venue
        ctx["availability"] = self.venue.availability.order_by("date", "starts_at")
        return ctx


class _VenueFormMixin(UniqueRaceMixin, FormPageMixin, NextUrlMixin, HostRequiredMixin):
    form_class = VenueForm
    integrity_error_message = (
        "A venue with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_cancel_url(self):
        return self.with_next(self.url("tournament:venue_list"))

    def still_in_league(self) -> bool:
        """False once the saved leagues exclude the URL league (its detail URL would 404)."""
        return self.league_venues().filter(pk=self.object.pk).exists()


class VenueCreateView(_VenueFormMixin, _VenueScopedMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New venue in {self.league.abbrev}"

    def get_success_url(self):
        # Mid round-trip, the new venue still needs a window: go to its detail page.
        if self.get_next_url():
            if not self.still_in_league():
                return self.get_cancel_url()
            return self.with_next(self.url("tournament:venue_detail", pk=self.object.pk))
        return self.url("tournament:venue_list")


class VenueUpdateView(_VenueFormMixin, _VenueScopedMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.venue

    def get_form_title(self):
        return f"Edit venue: {self.object.name}"

    def get_success_url(self):
        if not self.still_in_league():
            return self.get_cancel_url()
        return self.with_next(self.venue_detail_url())


class VenueDeleteView(HostRequiredMixin, _VenueScopedMixin, ConfirmDeleteView):
    def get_object(self, queryset=None):
        return self.venue

    def get_success_url(self):
        return self.url("tournament:venue_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        windows = self.object.availability.count()
        if windows:
            warning = (
                f"This venue has {windows} availability window(s); "
                "they will be removed along with the venue."
            )
        else:
            warning = "This venue has no availability windows."
        leagues = list(self.object.leagues.values_list("abbrev", flat=True))
        if len(leagues) != 1:
            used_by = ", ".join(leagues) if leagues else "all leagues"
            warning += f" It is shared ({used_by}); deleting it removes it for all leagues."
        ctx.update(
            confirm_heading=f"Delete venue: {self.object.name}",
            confirm_warning=warning,
            submit_label="Delete venue",
        )
        return ctx


class _AvailabilityMixin(HostRequiredMixin, _VenueScopedMixin):
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.venue.availability.all()

    def get_success_url(self):
        return self.venue_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(venue=self.venue, **kwargs)


class _AvailabilityFormMixin(FormPageMixin, _AvailabilityMixin):
    form_class = VenueAvailabilityForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "venue": self.venue}

    def get_cancel_url(self):
        return self.venue_detail_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return response


class AvailabilityCreateView(NextUrlMixin, _AvailabilityFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New window for {self.venue.name}"

    def get_cancel_url(self):
        return self.with_next(self.venue_detail_url())

    def get_success_url(self):
        # Adding a window completes the round-trip: consume ``next``.
        return safe_next_url(self.request) or self.venue_detail_url()


class AvailabilityUpdateView(_AvailabilityFormMixin, UpdateView):
    def get_form_title(self):
        return f"Edit window on {self.object.date}"


class AvailabilityDeleteView(_AvailabilityMixin, ConfirmDeleteView):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window = self.object
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {window.date:%Y-%m-%d} "
                f"({window.starts_at:%H:%M}-{window.ends_at:%H:%M})"
            ),
            confirm_warning="The venue will lose this window of availability.",
            submit_label="Delete window",
        )
        return ctx
