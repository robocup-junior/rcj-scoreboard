"""HTML class-based views for Team CRUD (issue #12).

Read views use ``PublicOrMemberMixin`` so editors and anonymous viewers
of public tournaments can see the roster. All mutating views use
``HostRequiredMixin`` — per Phase 1 policy (see memory:
feedback_editor_role_phase1.md), editors are scorekeeper-only and
cannot CRUD teams. Every view composes ``_LeagueScopedMixin`` to
resolve ``self.get_league()`` from the ``<abbrev>`` URL kwarg.

The bulk CSV import flow (upload + confirm) lives in
:mod:`core.team_import_views` — split out because it carries ~180
lines of session / transaction plumbing and its own test module.
"""

from collections import OrderedDict

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import TeamForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import Team
from core.scopes import can_edit_tournament, can_enter_results


class TeamListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Roster for one league.

    Visible to anyone who can see the tournament (public for public
    tournaments, members for private). Host-only chrome (New / Import /
    Edit / Delete buttons) is template-gated on ``can_edit``. Mentor /
    members columns are template-gated on ``can_see_member_fields`` so
    anonymous viewers of a public tournament do not see PII about
    minors.
    """

    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["can_see_member_fields"] = self.request.user.is_authenticated and can_enter_results(
            self.request.user, self.tournament
        )
        return ctx


class TournamentTeamListView(PublicOrMemberMixin, TemplateView):
    """Tournament-wide roster grouped by league.

    The per-league :class:`TeamListView` is the detail view; this one
    is the sidebar's Teams-row destination and the natural landing
    when a host wants to see everyone in one place without drilling
    into each league.

    Visibility mirrors the per-league view: public tournaments are
    visible to anonymous callers (through ``PublicOrMemberMixin``),
    private tournaments 404 for non-members. Host-only chrome is
    gated on ``can_edit``; member-field PII is gated on
    ``can_see_member_fields`` so anonymous viewers of a public
    tournament never see mentor / member names.
    """

    template_name = "team/list_all.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        teams = (
            Team.objects.filter(league__tournament=self.tournament)
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name", "id")
        )
        # Preserve league ordering from the queryset; grouping by
        # league keeps the page legible when a tournament has several
        # leagues with overlapping team-name vocabularies.
        groups: OrderedDict[object, list[Team]] = OrderedDict()
        for team in teams:
            groups.setdefault(team.league, []).append(team)
        ctx["tournament"] = self.tournament
        ctx["teams_by_league"] = list(groups.items())
        ctx["total_count"] = len(teams)
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["can_see_member_fields"] = self.request.user.is_authenticated and can_enter_results(
            self.request.user, self.tournament
        )
        return ctx


class TeamCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new team in the current league. Host-only.

    ``league`` is passed to ``TeamForm`` via ``get_form_kwargs``; the
    form pins it on ``self.instance`` at construction time so
    ``validate_unique`` runs with ``(league, name)`` /
    ``(league, start_number)`` in scope and collisions surface as
    proper field errors. The race-safety ``IntegrityError`` catch
    mirrors LeagueCreateView: ``validate_unique`` catches the common
    collision, but two concurrent inserts can both pass validation and
    collide at the DB layer — surface as a form-level error rather
    than a 500.
    """

    form_class = TeamForm
    template_name = "team/form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"New team in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:team_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class TeamUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a team. Host-only.

    URL tampering ("edit pk=42 under league=IR even though pk=42 is
    in league=VIS") 404s instead of editing the wrong team — the
    queryset scopes to self.get_league().teams so a cross-league pk
    simply does not match.
    """

    form_class = TeamForm
    template_name = "team/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_form_kwargs(self):
        # UpdateView already attaches the team instance (which carries
        # a league FK) to the form, so setting ``instance.league`` in
        # ``TeamForm.__init__`` is a no-op here. Passing ``league``
        # anyway keeps the view layer uniform with TeamCreateView and
        # documents the invariant.
        kwargs = super().get_form_kwargs()
        kwargs["league"] = self.get_league()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"Edit team: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)


class TeamDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a team. Host-only.

    PROTECT via StageEntry.team (and Match.* when #16 lands) blocks
    the DB-level cascade once the team is in play, so we do not need
    a typed-name confirmation gate — a misclick before any stage
    entry exists is recoverable (re-create via form or re-import).

    HTTP DELETE is stripped from http_method_names for consistency
    with League/Stage delete: Django's DeletionMixin.delete() is
    wired to dispatch independently of post(), so keeping DELETE
    available would bypass the confirmation page with a raw HTTP
    DELETE + CSRF token.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "team/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "team"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage_entry_count"] = self.object.stage_entries.count()
        # Match-count cannot be computed until #16 adds the Match model
        # with a FK to Team. Until then, zero is the accurate placeholder.
        ctx["match_count"] = 0
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            self.object = self.get_object()
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This team cannot be deleted because it is entered "
                "in one or more stages. Withdraw its stage entries "
                "first, or delete the stage."
            )
            return self.render_to_response(ctx)
