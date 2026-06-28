"""HTML class-based views for Referee + RefereeAvailability CRUD.

Referees are TOURNAMENT-scoped (a direct FK to Tournament), unlike
teams/venues which hang off a league. So these views compose the plain
tournament mixins (``PublicOrMemberMixin`` for read, ``HostRequiredMixin``
for mutations) plus a local ``_RefereeScopedMixin`` that resolves
``self.get_referee()`` from ``<pk>`` scoped to ``self.tournament``.

League eligibility is a UI proxy: ``RefereeForm`` exposes the tournament's
leagues as checkboxes and the create/update views call
``form.sync_eligibility`` inside their transaction to diff the
``RefereeLeagueEligibility`` rows. Availability windows are a per-referee
sub-resource mirroring venue availability — minus the warning flow, since
``RefereeAvailability.clean()`` rejects out-of-range windows outright.
"""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Count, F, ProtectedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import RefereeAvailabilityForm, RefereeForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _TournamentScopedMixin
from core.nav import NextUrlMixin, safe_next_url
from core.schedule import partition_assignments, referee_assignments_qs
from core.scopes import can_edit_tournament
from soccer.models import Referee


class _RefereeScopedMixin(_TournamentScopedMixin):
    """Adds ``self.get_referee()`` resolving the referee from ``<pk>``.

    Scopes through ``self.tournament.referees`` so a referee pk tampered
    into the URL under another tournament's slug 404s instead of leaking
    or editing a foreign row. Dispatch-free, matching the other scoped
    mixins; must combine with a visibility/role mixin that sets
    ``self.tournament`` first.
    """

    referee_url_kwarg = "pk"

    def get_referee(self) -> Referee:
        if not hasattr(self, "_referee_cache"):
            self._referee_cache = get_object_or_404(
                self.tournament.referees,
                pk=self.kwargs[self.referee_url_kwarg],
            )
        return self._referee_cache


class RefereeListView(NextUrlMixin, PublicOrMemberMixin, ListView):
    """Tournament-wide referee list. Host-only chrome gated on ``can_edit``."""

    template_name = "referee/list.html"
    context_object_name = "referees"

    def get_queryset(self):
        # Replicate Referee.Meta.ordering explicitly: annotate(Count()) adds a
        # GROUP BY that drops the model's default ordering, so we must re-apply
        # F("position").asc(nulls_last=True) here — a plain ORDER BY position
        # would reintroduce the SQLite-vs-Postgres NULL-ordering divergence the
        # model deliberately pins with nulls_last.
        return (
            self.tournament.referees.annotate(availability_count=Count("availability"))
            .prefetch_related("league_eligibilities__league")
            .order_by(F("position").asc(nulls_last=True), "last_name", "first_name", "id")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        return ctx


class RefereeDetailView(NextUrlMixin, PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    """Referee metadata + eligibility + availability list, with an inline
    "add window" form on the page. Host-only chrome is template-gated."""

    template_name = "referee/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.get_referee()
        ctx["tournament"] = self.tournament
        ctx["referee"] = referee
        ctx["eligible_leagues"] = [
            elig.league for elig in referee.league_eligibilities.select_related("league")
        ]
        ctx["availability"] = referee.availability.order_by("starts_at")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        # Unbound form for the inline "add window" affordance; it POSTs to
        # the availability-create view, which re-renders the dedicated page
        # on validation error.
        if ctx["can_edit"]:
            ctx["availability_form"] = RefereeAvailabilityForm(referee=referee)
        return ctx


class RefereeMatchesView(PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    """Public per-referee schedule: that referee's upcoming + past matches.

    Read-only and gated by PublicOrMemberMixin, so it is visible to anyone
    for a public tournament and 404s for private tournaments to non-members,
    matching the rest of the referee surface.
    """

    template_name = "referee/matches.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.get_referee()
        upcoming, unscheduled, past = partition_assignments(referee_assignments_qs([referee.pk]))
        ctx["tournament"] = self.tournament
        ctx["referee"] = referee
        ctx["schedule_title"] = f"{referee.first_name} {referee.last_name}"
        ctx["upcoming"] = upcoming
        ctx["unscheduled"] = unscheduled
        ctx["past"] = past
        return ctx


class MyMatchesView(LoginRequiredMixin, PublicOrMemberMixin, TemplateView):
    """The logged-in user's own schedule in THIS tournament.

    Auto-resolves the Referee record linked to request.user within the
    tournament (404 if they are not a referee here), so a referee need not
    know their own id. Read-only.
    """

    template_name = "referee/matches.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.tournament.referees.filter(user=self.request.user).first()
        if referee is None:
            raise Http404("You are not a referee in this tournament.")
        upcoming, unscheduled, past = partition_assignments(referee_assignments_qs([referee.pk]))
        ctx["tournament"] = self.tournament
        ctx["referee"] = referee
        ctx["schedule_title"] = f"My matches — {referee.first_name} {referee.last_name}"
        ctx["upcoming"] = upcoming
        ctx["unscheduled"] = unscheduled
        ctx["past"] = past
        return ctx


class RefereeCreateView(NextUrlMixin, HostRequiredMixin, CreateView):
    """Create a referee + its league eligibility. Host-only.

    Only tournament scope is needed (no referee pk yet), and
    ``HostRequiredMixin`` already resolves ``self.tournament``.
    """

    form_class = RefereeForm
    template_name = "referee/form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tournament"] = self.tournament
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["form_title"] = "New referee"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()
            form.sync_eligibility(self.object)
        # Creating a referee is an INTERMEDIATE step: the referee still has
        # no availability windows. When ``next`` is present, send the host to
        # the referee detail page (carrying ``next``) to add a window via the
        # inline form rather than jumping back early. The detail page is the
        # default destination regardless, so the only change is carrying
        # ``next`` onto it.
        return redirect(
            self.with_next(
                reverse(
                    "tournament:referee_detail",
                    kwargs={"slug": self.tournament.slug, "pk": self.object.pk},
                )
            )
        )


class RefereeUpdateView(NextUrlMixin, HostRequiredMixin, _RefereeScopedMixin, UpdateView):
    """Edit a referee + its league eligibility. Host-only."""

    form_class = RefereeForm
    template_name = "referee/form.html"
    pk_url_kwarg = "pk"

    def get_object(self, queryset=None):
        return self.get_referee()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tournament"] = self.tournament
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["form_title"] = f"Edit referee: {self.object.first_name} {self.object.last_name}"
        ctx["submit_label"] = "Save"
        return ctx

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()
            form.sync_eligibility(self.object)
        # Carry ``next`` onto the detail redirect so editing an existing
        # referee mid-fix keeps the host in the auto-place round-trip.
        return redirect(
            self.with_next(
                reverse(
                    "tournament:referee_detail",
                    kwargs={"slug": self.tournament.slug, "pk": self.object.pk},
                )
            )
        )


class RefereeDeleteView(HostRequiredMixin, _RefereeScopedMixin, DeleteView):
    """Delete a referee. Host-only. Single-button confirmation.

    ``RefereeAvailability`` / ``RefereeLeagueEligibility`` /
    ``RefereeTeamConflict`` rows CASCADE, but ``MatchReferee.referee`` is
    PROTECT — a referee already assigned to a match cannot be deleted.
    Catch ``ProtectedError`` and re-render with a message instead of 500.
    HTTP DELETE is stripped so a CSRF-bearing host cannot bypass the
    confirmation page.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "referee/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "referee"

    def get_object(self, queryset=None):
        return self.get_referee()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["assignment_count"] = self.object.match_assignments.count()
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse("tournament:referee_list", kwargs={"slug": self.tournament.slug})

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            self.object = self.get_object()
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This referee cannot be deleted because they are assigned "
                "to one or more matches. Remove those assignments first."
            )
            return self.render_to_response(ctx)


class RefereeAvailabilityCreateView(
    NextUrlMixin, HostRequiredMixin, _RefereeScopedMixin, CreateView
):
    """Create one availability window for the scoped referee. Host-only."""

    form_class = RefereeAvailabilityForm
    template_name = "referee/availability_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["referee"] = self.get_referee()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["referee"] = self.get_referee()
        ctx["form_title"] = (
            f"New window for {self.get_referee().first_name} {self.get_referee().last_name}"
        )
        ctx["submit_label"] = "Create"
        return ctx

    def get_success_url(self):
        # Adding a window is the TERMINAL step that satisfies the referee
        # precondition: consume ``next`` and jump straight back when it is
        # present (and same-host). Otherwise fall back to the referee detail.
        next_url = safe_next_url(self.request)
        if next_url:
            return next_url
        return reverse(
            "tournament:referee_detail",
            kwargs={"slug": self.tournament.slug, "pk": self.get_referee().pk},
        )


class RefereeAvailabilityUpdateView(HostRequiredMixin, _RefereeScopedMixin, UpdateView):
    """Edit one availability window. Host-only.

    Scoped queryset is ``self.get_referee().availability`` so a
    cross-referee ``aid`` tamper attempt 404s instead of editing the
    wrong row.
    """

    form_class = RefereeAvailabilityForm
    template_name = "referee/availability_form.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_referee().availability.all()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["referee"] = self.get_referee()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["referee"] = self.get_referee()
        ctx["form_title"] = "Edit availability window"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:referee_detail",
            kwargs={"slug": self.tournament.slug, "pk": self.get_referee().pk},
        )


class RefereeAvailabilityDeleteView(HostRequiredMixin, _RefereeScopedMixin, DeleteView):
    """Delete one availability window. Host-only. Single-button.

    HTTP DELETE is stripped so a CSRF-bearing host cannot bypass the
    confirmation page with a raw DELETE request.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "referee/availability_delete.html"
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.get_referee().availability.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["referee"] = self.get_referee()
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:referee_detail",
            kwargs={"slug": self.tournament.slug, "pk": self.get_referee().pk},
        )
