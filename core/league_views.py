"""HTML class-based views for League + Stage CRUD (issue #11).

Mirrors the structure of ``core.tournament_views``: mutating views
use ``HostRequiredMixin``, read views use ``PublicOrMemberMixin``.
Each league-specific view composes ``_LeagueScopedMixin`` to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.forms import LeagueCreateForm, LeagueUpdateForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class LeagueListView(PublicOrMemberMixin, ListView):
    """Reorderable list of leagues in a tournament.

    Read-gated: visible to anyone who can see the tournament (public +
    members). Drag-drop reorder chrome and create/edit/delete buttons
    are template-gated on ``can_edit``.
    """

    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class LeagueCreateView(HostRequiredMixin, CreateView):
    """Create a new league. Host-only (site/region admins pass via HostRequiredMixin).

    The ``tournament`` FK and ``order`` field are set in form_valid:
    tournament from the URL, order auto-appended as max(existing)+1.
    Race handling mirrors TournamentCreateView — concurrent inserts
    that both pass validate_unique but collide at the DB layer surface
    as a form-level error rather than a 500.
    """

    form_class = LeagueCreateForm
    template_name = "league/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = "New league"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.tournament = self.tournament
        current_max = self.tournament.leagues.aggregate(m=Max("order"))["m"] or 0
        form.instance.order = current_max + 1
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=self.object.abbrev,
        )


class LeagueDetailView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """League detail = metadata + reorderable stages list.

    Read-gated like LeagueListView. Host-only chrome (edit/delete
    buttons, drag handles, new-stage button) is template-gated on
    ``can_edit``.
    """

    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stages"] = self.get_league().stages.order_by("order")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class LeagueUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a league. Host-only. Uses _LeagueScopedMixin to resolve the
    target row; UpdateView's get_object is overridden to defer to
    self.get_league() so a single code path resolves the league.
    """

    form_class = LeagueUpdateForm
    template_name = "league/form.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit {self.object.abbrev}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": self.tournament.slug, "abbrev": self.object.abbrev},
        )

    def form_valid(self, form):
        # Mirror of LeagueCreateView race handling: validate_unique catches
        # the common case, but concurrent renames can race at the DB layer.
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)


class _Stub(View):
    """Placeholder while the rest of #11's views are filled in task-by-task.

    Removed in Task 15 once all real views exist.
    """

    def get(self, request, *args, **kwargs):
        return HttpResponse("stub", status=501)

    post = get
