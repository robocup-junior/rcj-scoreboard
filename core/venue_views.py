"""HTML class-based views for Venue + VenueAvailability CRUD (#13).

Read views use ``PublicOrMemberMixin``; all mutating views use
``HostRequiredMixin`` (editors are scorekeeper-only).

Every view composes ``_LeagueScopedMixin`` to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg. Venue-scoped
views additionally compose ``_VenueScopedMixin`` to resolve
``self.get_venue()`` from the ``<pk>`` kwarg.

Venues are scoped through both the league's M2M and a
``tournament_id`` filter: universal (empty-M2M) venues are invisible
here; multi-league venues appear under every linked league; corrupt
cross-tournament M2M rows are excluded by the tournament_id check.
"""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import VenueAvailabilityForm, VenueForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import Venue
from core.nav import NextUrlMixin, safe_next_url
from core.scopes import can_edit_tournament


class _VenueScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_venue()`` resolving the venue from ``<pk>``.

    Scopes through ``self.get_league().venues`` AND requires
    ``Venue.tournament_id == self.tournament.pk``. Both checks are
    required: the M2M alone would let a corrupt cross-tournament row
    leak a venue from another tournament; universal (empty-M2M) venues
    are invisible here; multi-league venues appear under every linked
    league within the same tournament.

    Does NOT override dispatch, matching ``_LeagueScopedMixin``'s
    contract.
    """

    venue_url_kwarg = "pk"

    def get_venue(self) -> Venue:
        if not hasattr(self, "_venue_cache"):
            self._venue_cache = get_object_or_404(
                self.get_league().venues.filter(tournament_id=self.tournament.pk),
                pk=self.kwargs[self.venue_url_kwarg],
            )
        return self._venue_cache


class VenueListView(NextUrlMixin, PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Per-league venue list. Host-only chrome gated on ``can_edit``."""

    template_name = "venue/list.html"
    context_object_name = "venues"

    def get_queryset(self):
        return (
            self.get_league()
            .venues.filter(tournament_id=self.tournament.pk)
            .annotate(availability_count=Count("availability"))
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        return ctx


class VenueDetailView(NextUrlMixin, PublicOrMemberMixin, _VenueScopedMixin, TemplateView):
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
        return ctx


class VenueCreateView(NextUrlMixin, HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new venue pinned to the URL league.

    ``validate_unique`` catches the common (tournament, name)
    collision before save; concurrent inserts that both pass
    validation hit IntegrityError at commit and are converted into
    a non-field form error. After save, ``venue.leagues`` is set to
    ``[url_league]`` inside the same atomic block; universal and
    multi-league venues are admin-only.
    """

    form_class = VenueForm
    template_name = "venue/form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"New venue in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                self.object.leagues.set([self.get_league()])
        except IntegrityError:
            form.add_error(
                None,
                "A venue with this name already exists in this tournament. Try a different name.",
            )
            return self.form_invalid(form)
        # Creating a venue is an INTERMEDIATE step of the guided round-trip:
        # the venue still has no availability windows, so when ``next`` is
        # present, send the host to the venue detail page (carrying ``next``)
        # to add a window rather than jumping back early. No ``next`` -> the
        # original venue-list redirect.
        next_url = self.get_next_url()
        if next_url:
            return redirect(
                self.with_next(
                    reverse(
                        "tournament:venue_detail",
                        kwargs={
                            "slug": self.tournament.slug,
                            "abbrev": self.get_league().abbrev,
                            "pk": self.object.pk,
                        },
                    )
                )
            )
        return redirect(
            "tournament:venue_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class VenueUpdateView(NextUrlMixin, HostRequiredMixin, _VenueScopedMixin, UpdateView):
    """Edit a venue. Host-only.

    ``venue.leagues`` is intentionally NOT re-assigned here so
    admin-created multi-league venues survive a per-league edit
    unchanged.
    """

    form_class = VenueForm
    template_name = "venue/form.html"
    pk_url_kwarg = "pk"

    def get_object(self, queryset=None):
        return self.get_venue()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"Edit venue: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        # Carry ``next`` onto the detail redirect so editing an existing
        # venue mid-fix keeps the host in the auto-place round-trip.
        return self.with_next(
            reverse(
                "tournament:venue_detail",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": self.get_league().abbrev,
                    "pk": self.object.pk,
                },
            )
        )

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                None,
                "A venue with this name already exists in this tournament. Try a different name.",
            )
            return self.form_invalid(form)


class VenueDeleteView(HostRequiredMixin, _VenueScopedMixin, DeleteView):
    """Delete a venue. Host-only. Single-button confirmation.

    ``VenueAvailability`` rows CASCADE. HTTP ``DELETE`` is stripped
    from ``http_method_names`` so a CSRF-bearing host cannot bypass
    the confirmation page with a raw DELETE request.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "venue/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "venue"

    def get_object(self, queryset=None):
        return self.get_venue()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["availability_count"] = self.object.availability.count()
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )


class AvailabilityCreateView(NextUrlMixin, HostRequiredMixin, _VenueScopedMixin, CreateView):
    """Create one availability window for the scoped venue.

    On successful save, any non-blocking warnings collected by the
    form are pushed into Django's messages framework at WARNING
    level. The redirect target (venue detail) renders them via the
    messages include in ``templates/base.html``. The save still
    succeeds — warnings are informational, not errors.
    """

    form_class = VenueAvailabilityForm
    template_name = "venue/availability_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["venue"] = self.get_venue()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        ctx["form_title"] = f"New window for {self.get_venue().name}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        self.object = form.save()
        for warning in form.warnings:
            messages.warning(self.request, warning)
        # Adding a window is the TERMINAL step that satisfies the venue
        # precondition: consume ``next`` and jump straight back when it is
        # present (and same-host). Otherwise fall back to the venue detail.
        next_url = safe_next_url(self.request)
        if next_url:
            return redirect(next_url)
        return redirect(
            "tournament:venue_detail",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=self.get_venue().pk,
        )


class AvailabilityUpdateView(HostRequiredMixin, _VenueScopedMixin, UpdateView):
    """Edit one availability window. Host-only.

    Scoped queryset is ``self.get_venue().availability.all()`` so a
    cross-venue ``aid`` tampering attempt 404s instead of editing
    the wrong row. Warning-surfacing mirrors AvailabilityCreateView.
    """

    form_class = VenueAvailabilityForm
    template_name = "venue/availability_form.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_venue().availability.all()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["venue"] = self.get_venue()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        ctx["form_title"] = f"Edit window on {self.object.date}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_venue().pk,
            },
        )

    def form_valid(self, form):
        response = super().form_valid(form)
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return response


# --- Availability CRUD ---


class AvailabilityDeleteView(HostRequiredMixin, _VenueScopedMixin, DeleteView):
    """Delete one availability window. Host-only. Single-button.

    HTTP DELETE is stripped so a CSRF-bearing host cannot bypass the
    confirmation page with a raw DELETE request.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "venue/availability_delete.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_venue().availability.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["venue"] = self.get_venue()
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_venue().pk,
            },
        )
