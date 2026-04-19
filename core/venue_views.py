"""HTML class-based views for Venue + VenueAvailability CRUD (#13).

Read views use ``PublicOrMemberMixin`` so editors and anonymous
viewers of public tournaments can see which venues exist. All
mutating views use ``HostRequiredMixin`` — per Phase 1 policy (see
memory: feedback_editor_role_phase1.md), editors are scorekeeper-only
and cannot manage venues.

Every view composes ``_LeagueScopedMixin`` (from #11) to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg. Venue-scoped
views additionally compose ``_VenueScopedMixin`` (below) to resolve
``self.get_venue()`` from the ``<pk>`` kwarg.

Per-league URL scoping: ``_VenueScopedMixin`` resolves venues
through ``self.get_league().venues.filter(tournament_id=
self.tournament.pk)``. Universal (empty-M2M) venues are invisible
here — they live in admin. Multi-league venues within the same
tournament are visible from every league they're linked to.
Cross-tournament corrupt M2M rows are filtered out by the
tournament_id check (the M2M alone would let them leak).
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
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class _VenueScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_venue()`` resolving the venue from ``<pk>``.

    Scopes through ``self.get_league().venues`` (reverse M2M from
    League) AND requires ``Venue.tournament_id == self.tournament.pk``.
    Both checks are required: the M2M alone would let a corrupt
    cross-tournament M2M row leak a venue from another tournament into
    this URL tree (the cross-tournament invariant is documented but not
    DB-enforced). Universal (empty-M2M) venues are not visible here;
    multi-league venues are visible from every league they're linked to
    within the same tournament.

    Does NOT override dispatch: keeps the mixin safe to drop into any
    order in the bases list, matching ``_LeagueScopedMixin``'s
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


class VenueListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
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


class VenueCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new venue pinned to the URL league.

    Follows TeamCreateView's race-safety pattern: ``validate_unique``
    catches the common (tournament, name) collision before save;
    concurrent inserts that both pass validation hit IntegrityError
    at commit and are converted into a field-level form error.

    After save, ``venue.leagues = [url_league]`` is set inside the
    same atomic block — this is how the per-league UI pins a new
    venue to exactly one league (per Q4: universal and multi-league
    venues are admin-only).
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
        ctx["nav_items"] = _nav_items(self.tournament)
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
        return redirect(
            "tournament:venue_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class VenueUpdateView(HostRequiredMixin, _VenueScopedMixin, UpdateView):
    """Edit a venue. Host-only.

    Scoped through ``_VenueScopedMixin`` so cross-league URL tampering
    404s. ``venue.leagues`` is intentionally NOT re-assigned here —
    admin-created multi-league venues survive an edit from any of
    their per-league URLs unchanged. Universal (empty-M2M) venues are
    not reachable through this URL tree at all (they live in admin).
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
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit venue: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:venue_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.object.pk,
            },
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

    Scoped through ``_VenueScopedMixin`` so cross-league URL tampering
    404s. No typed-name gate (Q3): venue has no PROTECTed children in
    Phase 1 — ``VenueAvailability`` CASCADEs, and the eventual
    ``Match.venue`` FK is ``SET_NULL`` per parent spec §5.1.

    HTTP ``DELETE`` is stripped from ``http_method_names`` for the
    same reason Team / League / Stage delete strip it: Django's
    ``DeletionMixin.delete()`` is wired to ``View.dispatch`` indepen-
    dently of ``post()``, so leaving it enabled would let an
    authenticated host with a CSRF token bypass the confirmation page
    with a raw ``DELETE /.../venues/<pk>/delete/``.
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
        ctx["nav_items"] = _nav_items(self.tournament)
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


class AvailabilityCreateView(HostRequiredMixin, _VenueScopedMixin, CreateView):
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
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New window for {self.get_venue().name}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        self.object = form.save()
        for warning in form.warnings:
            messages.warning(self.request, warning)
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
        ctx["nav_items"] = _nav_items(self.tournament)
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

    Strips HTTP DELETE for the same reason Team/League/Stage/Venue
    delete strips it: Django's DeletionMixin.delete() dispatches
    independently of post(), so leaving it enabled would bypass the
    confirmation page via raw DELETE + CSRF.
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
        ctx["nav_items"] = _nav_items(self.tournament)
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
