"""HTML class-based views for Team CRUD and CSV import (issue #12).

Read views use ``PublicOrMemberMixin`` so editors and anonymous viewers
of public tournaments can see the roster. All mutating views use
``HostRequiredMixin`` — per Phase 1 policy (see memory:
feedback_editor_role_phase1.md), editors are scorekeeper-only and
cannot CRUD teams. Every view composes ``_LeagueScopedMixin`` to
resolve ``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import ListView
from django.views.generic.edit import CreateView, UpdateView

from core.forms import TeamForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.scopes import can_edit_tournament, can_enter_results
from core.tournament_views import _nav_items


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
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class TeamCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new team in the current league. Host-only.

    ``league`` is set in ``form_valid``; the form does not expose it
    so devtools cannot rewrite the hidden field. The race-safety
    `IntegrityError` catch mirrors LeagueCreateView: `validate_unique`
    catches the common collision, but two concurrent inserts can
    both pass validation and collide at the DB layer on
    `(league, name)` or `(league, start_number)` — surface as a
    form-level error rather than a 500.
    """

    form_class = TeamForm
    template_name = "team/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New team in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.league = self.get_league()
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

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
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
